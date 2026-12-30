"""Only structured observations from an approved Claude run can update its quota."""
import json
import unittest
from unittest.mock import patch

from mod_orchestra import claude_quota, modmap, parallel
from mod_orchestra.provider import ClaudeCodeProvider, FakeProvider
from test_parallel import Workers
from test_sprite_dispatch import FIRST, SpriteProject, designer


def event(**fields):
    return json.dumps({"type": "rate_limit_event", "session_id": "private",
                       "rate_limit_info": {"status": "allowed", **fields}})


class ClaudeObservations(unittest.TestCase):
    def test_live_unified_windows_report_zero_usage_and_distinct_resets(self):
        raw = event(rateLimitType="five_hour", resetsAt=1798670400, unifiedWindows={
            "five_hour": {"utilization": 0, "resetsAt": 1798670400},
            "seven_day": {"utilization": 0, "resetsAt": 1798848000},
        })
        rows = claude_quota.observations(raw, "private")
        self.assertEqual([(r["window"], r["remaining_pct"], r["resets_at"]) for r in rows], [
            ("five_hour", 100, 1798670400), ("seven_day", 100, 1798848000)])
        self.assertEqual(claude_quota.observations(raw, "another-session"), [])

    def test_nested_values_take_precedence_and_only_matching_window_warns(self):
        raw = event(status="allowed_warning", rateLimitType="five_hour", utilization=.75,
                    resetsAt=1900000000, unifiedWindows={
                        "five_hour": {"utilization": .875},
                        "seven_day": {"utilization": .25, "account": "private"},
                        "overage": {"utilization": 1},
                        "unknown": {"utilization": .5},
                    })
        rows = claude_quota.observations(raw)
        self.assertEqual([(r["window"], r["remaining_pct"], r["resets_at"], r["status"]) for r in rows], [
            ("five_hour", 12.5, 1900000000, "allowed_warning"), ("seven_day", 75, None, "reported")])
        self.assertNotIn("private", json.dumps(rows))

    def test_malformed_window_keeps_valid_sibling_and_flat_fallback(self):
        for invalid in ([], None, {}, {"utilization": True}, {"utilization": -1}, {"utilization": 2},
                        {"utilization": "0.3"}, {"utilization": 0, "resetsAt": False}):
            with self.subTest(invalid=invalid):
                raw = event(rateLimitType="five_hour", utilization=.5, unifiedWindows={
                    "five_hour": invalid, "seven_day": {"utilization": 1},
                })
                rows = claude_quota.observations(raw)
                self.assertEqual({r["window"]: r["remaining_pct"] for r in rows}, {"five_hour": 50, "seven_day": 0})

    def test_latest_observation_per_window_without_extra_unspecified_row(self):
        raw = "\n".join((
            event(unifiedWindows={"five_hour": {"utilization": .5}, "seven_day": {"utilization": .25}}),
            event(rateLimitType="seven_day", status="rejected", unifiedWindows={"seven_day": {"utilization": 1}}),
        ))
        rows = claude_quota.observations(raw)
        self.assertEqual([(r["window"], r["remaining_pct"], r["status"]) for r in rows], [
            ("five_hour", 50, "reported"), ("seven_day", 0, "rejected")])

    def test_windows_scopes_latest_and_no_private_data(self):
        raw = "\n".join((
            "$ claude -p ...", event(rateLimitType="five_hour", utilization=0),
            event(rateLimitType="seven_day", utilization=0, overageEnabled=True),
            event(rate_limit_type="seven_day_opus", utilization=1),
            event(rateLimitType="seven_day_sonnet", utilization=0.5, account="secret"),
            event(rateLimitType="five_hour", status="allowed_warning", utilization=.875, resetsAt=2000000000),
            event(rateLimitType="overage", utilization=.55),
        ))
        rows = claude_quota.observations(raw)
        self.assertEqual([(r["group"], r["window"], r["remaining_pct"]) for r in rows], [
            ("Claude Code", "five_hour", 12.5), ("Claude Code", "seven_day", 100),
            ("Opus", "seven_day", 0), ("Sonnet", "seven_day", 50)])
        self.assertEqual(rows[0], dict(group="Claude Code", window="five_hour", remaining_pct=12.5,
                                       remaining_count=None, status="allowed_warning", resets_at=2000000000))
        for extra in ("private", "secret", "overage", "account"):
            self.assertNotIn(extra, json.dumps(rows))

    def test_status_only_does_not_imply_a_balance(self):
        for status in ("allowed", "allowed_warning", "rejected"):
            row, = claude_quota.observations(event(status=status))
            self.assertEqual(row, dict(group="Claude Code", window="unspecified", remaining_pct=None,
                                       remaining_count=None, status=status, resets_at=None))

    def test_rejects_malformed_or_unknown_data(self):
        for fields in (dict(utilization=True), dict(utilization=-.1), dict(utilization=1.1),
                       dict(utilization=float("nan")), dict(utilization="0.1"), dict(resetsAt=True),
                       dict(resetsAt=2000000000000), dict(resets_at="unknown"), dict(status="error"),
                       dict(rateLimitType="secret"), dict(rateLimitType=[]),
                       dict(rateLimitType="five_hour", rate_limit_type="seven_day")):
            with self.subTest(fields=fields):
                self.assertEqual(claude_quota.observations(event(**fields)), [])
        duplicate = event().replace('"allowed"', '"allowed", "status":"rejected"')
        raw = "\n".join([duplicate, event(debug="X" * 9000), event() + "trailing data", event()[:-1]])
        self.assertEqual(claude_quota.observations(raw), [])

    def test_ignores_chat_tool_text_and_other_sessions(self):
        raw = "\n".join([event(), json.dumps(dict(type="result", result=event(), cost=65)),
                         json.dumps(dict(type="assistant", message=json.loads(event()))),
                         json.dumps(dict(type="user", content=event())), "stderr " + event()])
        self.assertEqual(claude_quota.observations(raw, "different-session"), [])


class ClaudeQuotaDispatch(SpriteProject):
    def test_real_adapter_rejection_records_status_without_a_second_call(self):
        def rejected(cmd, *, log, **_):
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(event(status="rejected", errorCode="credits_required") + "\n" +
                           json.dumps(dict(type="result", session_id="private", is_error=True, result="limit")))
            return dict(duration_s=.1, exit_code=1, killed=False)

        with patch("mod_orchestra.provider.run_logged", side_effect=rejected) as run, \
                patch("mod_orchestra.quota.save_claude") as save:
            outcome = self.send(ClaudeCodeProvider(binary="simulation"))
        self.assertEqual(outcome["task_state"], "FAILED")
        run.assert_called_once()
        save.assert_called_once()
        store, rows, observed = save.call_args.args
        self.assertIs(store, self.store)
        self.assertEqual(rows[0]["status"], "credits_required")
        self.assertGreater(observed, 0)

    def test_storage_error_does_not_discard_completed_work(self):
        provider = ClaudeCodeProvider(binary="simulation")
        scripted = designer(self.task, FIRST)
        scripted.reply = event(utilization=.5) + "\n" + scripted.reply
        with patch.object(provider, "run", side_effect=scripted.run), \
                patch("mod_orchestra.quota.save_claude", side_effect=RuntimeError("busy")) as save:
            outcome = self.send(provider)
        self.assertEqual(outcome["task_state"], "DONE")
        save.assert_called_once()

    def test_fake_provider_cannot_supply_claude_quota(self):
        with patch("mod_orchestra.quota.save_claude") as save:
            self.send(FakeProvider(event(utilization=.5)))
        save.assert_not_called()

    def test_staged_pair_records_both_workers_outside_publication(self):
        code = modmap.request_feature(self.store, "gems", title="Double jump",
                                      description="Jump midair", acceptance=["jump twice"])["task"]
        tasks = {t["id"]: t for t in self.store.tasks("gems")}
        workers = Workers()
        provider = ClaudeCodeProvider(binary="simulation")

        def scripted(env, log):
            result = workers.run(env, log)
            result.raw_output = event(utilization=.25 if env.role == "coder" else .5)
            return result

        with patch.object(provider, "run", side_effect=scripted), patch("mod_orchestra.quota.save_claude") as save:
            results = parallel.run_pair(self.store, "gems", tasks[code], tasks[self.task], provider,
                                        guard=lambda local, publishing=False: None)
        self.assertEqual([r["task_state"] for r in results], ["DONE", "DONE"])
        self.assertCountEqual([call.args[1][0]["remaining_pct"] for call in save.call_args_list], [75, 50])
