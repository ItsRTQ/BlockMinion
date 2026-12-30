"""Account quota checks use the local broker with a simulated CLI response."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import agy_quota


def report(groups):
    return json.dumps({"status": "SUCCESS", "num_turns": 0, "conversation_id": "private", "response": "private",
                       "command": {"name": "usage", "data": {"description": "private", "groups": groups}}}).encode()


def group(*buckets):
    return {"name": "Gemini Models", "buckets": list(buckets)}


class TestAntigravityQuota(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.binary = folder / "agy.exe"
        self.binary.touch(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"CRAFTCTL_AGY_BIN": str(self.binary), "CRAFTCTL_HOME": "private",
                                                  "GRADLE_OPTS": "private", "JAVA_TOOL_OPTIONS": "private"}, clear=True))
        self.blocked = self.enterContext(patch.object(agy_quota.provider, "planning_blocked", return_value={}))
        self.run = self.enterContext(patch.object(agy_quota.broker, "run_logged", side_effect=self._respond))
        self.raw = report([])

    def _respond(self, cmd, *, cwd, log, timeout, env, max_output_bytes):
        self.assertEqual(cmd, [str(self.binary), "usage", "--json"])
        self.assertLessEqual(timeout, 15)
        self.assertLessEqual(max_output_bytes, 128 * 1024)
        self.assertNotIn("private", str(env))
        self.assertEqual(log.parent, cwd)
        self.assertEqual(list(cwd.iterdir()), [])
        log.write_bytes(self.raw)
        return {"exit_code": 0, "killed": False}

    def test_shared_windows_only_and_cleanup(self):
        self.raw = report([
            group({"id": "private", "description": "private", "window": "weekly", "name": "Weekly Limit Remaining",
                   "remaining_fraction": 0.625, "reset_time": "2026-12-31T00:58:35Z"},
                  {"window": "5h", "name": "Five Hour Limit Remaining", "remaining_fraction": 0}),
            {"name": "Claude and GPT models", "buckets": [{"window": "5h", "remaining_fraction": 1}]},
        ])
        status, rows = agy_quota.read_quota()
        self.run.assert_called_once()
        self.assertFalse(self.run.call_args.kwargs["cwd"].exists())
        self.assertEqual(status, "ok")
        self.assertEqual(rows, [
            {"group": "Gemini Models", "window": "seven_day", "remaining_pct": 62.5,
             "resets_at": int(datetime(2026, 12, 31, 0, 58, 35, tzinfo=timezone.utc).timestamp()),
             "status": "reported", "remaining_count": None},
            {"group": "Gemini Models", "window": "five_hour", "remaining_pct": 0, "resets_at": None,
             "status": "reported", "remaining_count": None},
            {"group": "Claude and GPT models", "window": "five_hour", "remaining_pct": 100, "resets_at": None,
             "status": "reported", "remaining_count": None},
        ])

    def test_counts_do_not_invent_percentages(self):
        self.raw = report([group({"window": "daily", "remaining_count": 0},
                                 {"window": "12h", "remaining_count": 7})])
        status, rows = agy_quota.read_quota()
        self.assertEqual(status, "ok")
        self.assertEqual([(r["window"], r["remaining_count"], r["remaining_pct"]) for r in rows],
                         [("daily", 0, None), ("12h", 7, None)])

    def test_no_quota_is_distinct_from_zero(self):
        self.assertEqual(agy_quota.read_quota(), ("empty", []))

    def test_partial_report_keeps_only_known_model_groups(self):
        names = ["Gemini 3.1 Pro", "Gemini Flash", "Gemini 3.5 Flash models"]
        self.raw = report([group({"window": "5h", "remaining_fraction": 0.2}) | {"name": name}
                           for name in [*names, "Unknown provider", "Gemini 123456789", "Model Credits"]])
        status, rows = agy_quota.read_quota()
        self.assertEqual(status, "partial")
        self.assertEqual([row["group"] for row in rows], names)

    def test_bad_data_never_resolves_as_a_balance(self):
        good = {"window": "weekly", "remaining_fraction": 0.42}
        malformed = [b"not json", b"x" * (128 * 1024 + 1), b'{"status":"SUCCESS","status":"SUCCESS"}',
                     report([]).replace(b"SUCCESS", b"ERROR"), report([]).replace(b"usage", b"other"),
                     report([]).replace(b'"num_turns": 0', b'"num_turns": 1'), report([group(None)]),
                     report([group("not an object")]), report([group([good])]),
                     report([group(good, good)]), report([group(good) | {"name": "person@example.com"}]),
                     report([group({"window": "weekly"})]), report([group(good | {"window": "private"})]),
                     report([group(good | {"reset_time": "2026-12-31"})]),
                     report([group({"window": "5h", "remaining_count": -1})])]
        malformed.extend(report([group(good | {"remaining_fraction": value})])
                         for value in (-0.2, 1.1, "10%", True, None, float("nan"), float("inf"), []))
        for self.raw in malformed:
            with self.subTest(prefix=self.raw[:30]):
                self.assertEqual(agy_quota.read_quota(), ("invalid", []))
                self.assertFalse(self.run.call_args.kwargs["cwd"].exists())

    def test_preconditions_do_not_launch(self):
        with patch.dict(os.environ, {"CRAFTCTL_AGY_BIN": str(self.binary.with_name("absent.exe"))}):
            self.assertEqual(agy_quota.read_quota(), ("unavailable", []))
        for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "AGY_ADC_AUTH"):
            with patch.dict(os.environ, {key: "true"}):
                self.assertEqual(agy_quota.read_quota(), ("unsupported", []))
        with patch.object(agy_quota, "PROJECTS", Path(tempfile.gettempdir())):
            self.assertEqual(agy_quota.read_quota(), ("blocked", []))
        self.blocked.return_value = {"antigravity-cli": "private"}
        self.assertEqual(agy_quota.read_quota(), ("blocked", []))
        self.run.assert_not_called()

    def test_failure_does_not_leak_output_or_retry(self):
        self.run.side_effect = [OSError("private"), {"exit_code": 1, "killed": False},
                                {"killed": True}, {"killed": True, "output_limit": True}]
        for expected in ("failed", "failed", "timeout", "invalid"):
            self.assertEqual(agy_quota.read_quota(), (expected, []))
            self.assertFalse(self.run.call_args.kwargs["cwd"].exists())
        self.assertEqual(self.run.call_count, 4)
