"""Local account limits are separate from project ledgers and never grant permission."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from mod_orchestra import agy_quota, quota
from mod_orchestra.state import Store
from mod_orchestra.validation import InputError


def limit(window, pct, group="Claude Code"):
    return {"window": window, "group": group, "remaining_pct": pct, "remaining_count": None,
            "resets_at": None, "status": "allowed"}


class QuotaTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(home) / "state.sqlite")
        self.store.set_global("provider", quota.AGY)
        self.entry = dict(provider=quota.CLAUDE, group="", window="five_hour", remaining_pct=12.5, resets_at=None)

    def rows(self, name):
        return quota.snapshot(self.store)["providers"][name]["rows"]

    def test_snapshot_uses_configured_names_and_separates_providers(self):
        self.store.set_global("model:" + quota.AGY, "Gemini 3.1 Pro")
        self.store.set_global("role_models:" + quota.AGY, {"designer": "Flash", "coder": "Gemini 3.1 Pro"})
        with patch.dict(os.environ, CRAFTCTL_CLAUDE_MODEL="sonnet", CRAFTCTL_AGY_MODEL="unused"):
            with patch.object(agy_quota, "read_quota") as check:
                view = quota.snapshot(self.store)
                self.assertEqual(view["current"], quota.AGY)
                self.assertEqual(view["providers"][quota.AGY]["models"], ["Gemini 3.1 Pro", "Flash"])
                self.assertEqual(view["providers"][quota.CLAUDE]["models"], ["sonnet"])
                self.assertEqual(self.rows(quota.AGY), [])
                check.assert_not_called()

    def test_passive_and_manual_readings_persist_without_overwriting_each_other(self):
        quota.manual(self.store, self.entry)
        quota.save_claude(self.store, [limit("five_hour", 50), limit("seven_day", 33, "Opus")], 200)
        quota.save_claude(self.store, [limit("five_hour", 99)], 100)
        quota.manual(self.store, dict(self.entry, remaining_pct=0))
        self.store = Store(self.store.path)
        rows = self.rows(quota.CLAUDE)
        self.assertEqual([(r["source"], r["remaining_pct"]) for r in rows],
                         [("manual", 0), ("cli", 50), ("cli", 33)])
        quota.manual(self.store, dict(provider=quota.CLAUDE, group="", window="five_hour", clear=True))
        self.assertEqual(self.rows(quota.CLAUDE), rows[1:])
        self.assertEqual(self.store.projects(), [])
        self.assertEqual(self.store.get_global("provider"), quota.AGY)

    def test_parallel_workers_keep_latest_reading_per_pool(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            def worker(t):
                quota.save_claude(self.store, [limit("seven_day", t, "Sonnet" if t % 2 else "Opus")], t)
            list(pool.map(worker, reversed(range(10))))
        self.assertEqual({r["group"]: r["remaining_pct"] for r in self.rows(quota.CLAUDE)},
                         {"Sonnet": 9, "Opus": 8})

    def test_manual_requires_valid_current_model_but_can_remove_old_one(self):
        entry = dict(self.entry, provider=quota.GEMINI, group="Flash", resets_at=int(time.time()) + 1800)
        self.store.set_global("model:" + quota.GEMINI, "Flash")
        quota.manual(self.store, entry)
        self.assertEqual(self.rows(quota.GEMINI)[0]["resets_at"], entry["resets_at"])
        self.store.set_global("model:" + quota.GEMINI, "Pro")
        with self.assertRaises(InputError):
            quota.manual(self.store, entry)
        quota.manual(self.store, dict(provider=quota.GEMINI, group="Flash", window="five_hour", clear=True))
        self.assertEqual(self.rows(quota.GEMINI), [])

    def test_invalid_local_inputs_never_write_or_check_an_account(self):
        with patch.object(agy_quota, "read_quota") as check:
            for updates in ({"remaining_pct": n} for n in (True, -1, 101, float("nan"), "2", None)):
                with self.assertRaises(InputError):
                    quota.manual(self.store, self.entry | updates)
            for updates in ({"provider": quota.AGY}, {"provider": "fake"}, {"group": []}, {"group": "../foo"},
                            {"window": "billed"}, {"resets_at": True}, {"resets_at": 1}, {"resets_at": 1e99},
                            {"source": "cli"}, {"checked_at": 1}, {"clear": True}):
                with self.assertRaises(InputError):
                    quota.manual(self.store, self.entry | updates)
            self.assertEqual(self.rows(quota.CLAUDE), [])
            check.assert_not_called()

    def test_refresh_serializes_reads_retains_failed_snapshot_and_replaces_old_groups(self):
        payload = {"provider": quota.AGY}
        def read():
            # Neither a lock on the DB nor a second call while one is in flight.
            busy = quota.refresh(self.store, payload)
            self.assertEqual(busy["result"], "busy")
            self.assertFalse(busy["providers"][quota.AGY]["last_check_failed"])
            return "partial", [limit("five_hour", 0, "Gemini Models")]
        with patch.object(agy_quota, "read_quota", side_effect=read) as check:
            first = quota.refresh(self.store, payload)["providers"][quota.AGY]
            check.assert_called_once_with()
            self.assertTrue(first["partial"])
            self.assertFalse(first["last_check_failed"])
        with patch.object(agy_quota, "read_quota", return_value=("timeout", [])):
            failed = quota.refresh(self.store, payload)["providers"][quota.AGY]
            self.assertEqual(failed, first | {"last_check_failed": True})
        self.store = Store(self.store.path)
        self.assertEqual(quota.snapshot(self.store)["providers"][quota.AGY], failed)
        with patch.object(agy_quota, "read_quota", return_value=("ok", [limit("seven_day", 93, "GPT")])):
            new = quota.refresh(self.store, payload)["providers"][quota.AGY]
            self.assertFalse(new["partial"])
            self.assertFalse(new["last_check_failed"])
            self.assertEqual([r["group"] for r in new["rows"]], ["GPT"])
        self.assertEqual(quota.snapshot(Store(self.store.path))["providers"][quota.AGY], new)

    def test_account_without_visible_quota_clears_previous_readings_on_reopen(self):
        payload = {"provider": quota.AGY}
        for result in ("empty", "unsupported"):
            with self.subTest(result=result), patch.object(agy_quota, "read_quota", side_effect=[
                ("partial", [limit("five_hour", 60, "Gemini Models")]), (result, []),
            ]):
                first = quota.refresh(self.store, payload)["providers"][quota.AGY]
                self.assertTrue(first["rows"])
                self.assertFalse(first["last_check_failed"])
                cleared = quota.refresh(self.store, payload)["providers"][quota.AGY]
                self.assertEqual(cleared, first | {"rows": [], "partial": False, "last_check_failed": True})
                self.assertEqual(quota.snapshot(Store(self.store.path))["providers"][quota.AGY], cleared)
