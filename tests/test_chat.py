"""The project's main panel: talk with the coordinator, see the plan, Launch."""
import json
import unittest

from mod_orchestra import chat
from mod_orchestra.cli import dispatch as cli_dispatch, parser
from mod_orchestra.dispatch import dispatch
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError

from test_art_requests import Base, handoff


def turn(task, reply, plan="absent", status="DONE"):
    h = json.loads(handoff(task, status=status, card=False).split("```handoff\n")[1].split("\n```")[0])
    h["reply"] = reply
    if plan != "absent":
        h["plan"] = plan
    return FakeProvider("```handoff\n" + json.dumps(h) + "\n```")


class Chat(Base):
    def test_launch_rejects_a_plan_replaced_in_a_second_window(self):
        for text in ("more damage", "more range"):
            task = chat.send(self.store, "s_mod", text)["task"]
            plan = {"result": text, "steps": [{"action": "change", "card": "acid_spit", "text": text}]}
            dispatch(self.store, "s_mod", task_id=task, provider=turn(task, text, plan))
            if text == "more damage":
                reviewed = chat.view(self.store, "s_mod")["plan"]["turn"]
        with self.assertRaisesRegex(StateError, "plan changed"):
            chat.launch(self.store, "s_mod", expected_turn=reviewed)
        view = chat.view(Store(self.db), "s_mod")
        self.assertEqual(view["plan"]["turn"], reviewed)
        self.assertNotIn("launch", view["plan"])
        self.assertNotIn("run", view["plan"])
        self.assertEqual(view["review"]["candidate"]["turn"], task)
        decision = {"decision": "replace", "revision": view["review"]["revision"]}
        chat.review_decision(self.store, "s_mod", decision)
        with self.assertRaises(StateError):
            chat.review_decision(self.store, "s_mod", decision)
        self.assertIsNone(chat.current_plan(self.store, "s_mod")["launched"])
        self.assertTrue(chat.launch(self.store, "s_mod", expected_turn=task)["first"])

    def test_revision_survives_clarification_and_cannot_override_a_later_decision(self):
        pid = "s_mod"
        def propose(turn, text):
            chat.receive(self.store, pid, turn, {"reply": text, "plan": {"result": text, "steps": [
                {"action": "change", "card": "acid_spit", "text": text}]}})

        propose("first", "original")
        first = chat.view(self.store, pid)["plan"]
        propose("second", "revised")
        revision = chat.view(self.store, pid)["review"]["revision"]
        task = chat.send(self.store, pid, "and adjust the size")["task"]
        self.assertIn("revised", self.store.task_instructions(task))
        with self.assertRaises(StateError):
            chat.review_decision(self.store, pid, {"revision": revision, "decision": "replace"})
        worker = turn(task, "How big?", None, status="WAITING_USER")
        dispatch(self.store, pid, task_id=task, provider=worker)
        view = chat.view(self.store, pid)
        self.assertIsNone(view["review"]["candidate"])
        self.assertEqual(view["plan"]["turn"], "first")
        with self.assertRaises(StateError):
            chat.review_decision(self.store, pid, {"revision": view["review"]["revision"], "decision": "replace"})
        propose("third", "final")
        with self.assertRaises(StateError):
            chat.review_decision(self.store, pid, {"revision": revision, "decision": "keep"})
        decision = {"revision": chat.view(self.store, pid)["review"]["revision"], "decision": "keep"}
        self.store.add_event(pid, "user", "BACKUP_RESTORED", {})
        with self.assertRaises(StateError):
            chat.review_decision(self.store, pid, decision)
        chat.review_decision(self.store, pid, {"revision": chat.view(self.store, pid)["review"]["revision"],
                                               "decision": "keep"})
        with self.assertRaises(StateError):
            chat.launch(self.store, pid, revision=first["launch"]["revision"])
        with self.assertRaises(StateError):
            chat.discard(self.store, pid, revision=first["discard_revision"])
        self.assertEqual(chat.current_plan(self.store, pid)["turn"], "first")
        self.assertIsNone(chat.view(self.store, pid)["review"])

    def test_broken_animation_revision_cannot_replace_a_valid_plan(self):
        pid = "s_mod"
        chat.receive(self.store, pid, "first", {"plan": {"steps": [
            {"action": "change", "card": "acid_spit", "text": "slower"}]}})
        original = chat.current_plan(self.store, pid)
        animation = {"action": "ANIMATE", "kind": "mob", "target": "spitter"}
        idle = {"name": "idle", "what": "blink"}
        for clips in (None, "", "idle", [None], [], [{}], [idle, idle], [idle | {"what": None}],
                      [idle | {"loop": "false"}], [{"name": "cast", "what": "blink"}]):
            with self.subTest(clips=clips):
                step = animation if clips is None else animation | {"anims": clips}
                chat.receive(self.store, pid, "second", {"plan": {"steps": [step]}})
                review = chat.view(self.store, pid)["review"]
                self.assertIsNone(review["candidate"])
                with self.assertRaises(StateError):
                    chat.review_decision(self.store, pid, {"revision": review["revision"], "decision": "replace"})
                self.assertEqual(chat.current_plan(self.store, pid), original)
        chat.receive(self.store, pid, "third", {"plan": {"steps": [animation | {"anims": [idle]}]}})
        review = chat.view(self.store, pid)["review"]
        self.assertEqual(review["candidate"]["steps"][0]["action"], "animate")
        chat.review_decision(self.store, pid, {"revision": review["revision"], "decision": "replace"})
        self.assertEqual(chat.current_plan(self.store, pid)["turn"], "third")

    def test_plain_question_and_invalid_replies_preserve_original(self):
        pid = "s_mod"
        chat.receive(self.store, pid, "first", {"plan": {"steps": [
            {"action": "change", "card": "acid_spit", "text": "slower"}]}})
        current = chat.current_plan(self.store, pid)
        response = chat.receive(self.store, pid, "next", {"reply": "A complicated answer.",
                                  "questions": ["How long?", "How large?"], "plan": current})
        self.assertEqual(response["reply"], "How long?")
        for response in ({"plan": None}, {"reply": "Advice"}, {"choice": "bad"}, {"plan": []},
                         {"plan": {"steps": [{"action": "unknown"}]}}, {"plan": {"steps": []}},
                         {"plan": {"steps": [{"action": "feature"}]}}):
            chat.receive(self.store, pid, "next", response)
            self.assertEqual(chat.current_plan(self.store, pid), current)
            self.assertIsNone(chat.view(self.store, pid)["review"]["candidate"])
            with self.assertRaises(StateError):
                chat.launch(self.store, pid)

    def test_multiple_saves_are_one_unpaid_turn_and_block_a_stale_plan(self):
        out = chat.send(self.store, "s_mod", "slow the shot")
        task = out["task"]
        plan = {"result": "Slower", "steps": [{"action": "change", "card": "acid_spit", "text": "slower"}]}
        dispatch(self.store, "s_mod", task_id=task, provider=turn(task, "Slower", plan))
        updated = chat.send(self.store, "s_mod", "only at night")
        follow = chat.send(self.store, "s_mod", "and never on allies")
        self.assertEqual(follow["task"], updated["task"])
        self.assertEqual(len(self.store.runs("s_mod")), 1)
        self.assertEqual(chat.view(self.store, "s_mod")["pending_state"], "READY")
        self.assertIn("only at night", self.store.task_instructions(follow["task"]))
        self.assertIn("never on allies", self.store.task_instructions(follow["task"]))
        with self.assertRaisesRegex(StateError, "latest message"):
            chat.launch(self.store, "s_mod")

    def test_a_turn_records_the_reply_and_the_plan_and_launch_runs_it(self):
        out = chat.send(self.store, "s_mod", "I want the spit to leave an acid pool that hurts")
        brief = self.store.task_instructions(out["task"])
        self.assertIn("USER: I want the spit to leave an acid pool", brief); self.assertIn("## The project", brief); self.assertIn("(none yet)", brief)
        self.assertEqual(next(t for t in self.store.tasks("s_mod") if t["id"] == out["task"])["role"], "coordinator")
        v = chat.view(self.store, "s_mod"); self.assertFalse(v["thinking"]); self.assertEqual(v["pending_turn"], out["task"]); self.assertEqual(v["messages"][-1]["role"], "user")
        plan = {"result": "The spitter's spit leaves a pool on the ground that damages anyone standing in it.",
                "steps": [{"step": 1, "action": "change", "card": "acid_spit", "text": "the glob leaves an acid pool entity for 5 s that deals 1 damage per second"}]}
        res = dispatch(self.store, "s_mod", task_id=out["task"], provider=turn(out["task"], "Got it. An acid pool for 5 seconds, 1 damage per second — does that match what you had in mind?", plan))
        self.assertEqual(res["task_state"], "DONE", res.get("error"))
        v = chat.view(self.store, "s_mod")
        self.assertFalse(v["thinking"]); self.assertEqual(v["messages"][-1]["role"], "coordinator"); self.assertIn("acid pool for 5 seconds", v["messages"][-1]["text"])
        self.assertEqual(v["plan"]["steps"][0]["action"], "change"); self.assertEqual(v["plan"]["problems"], []); self.assertIsNone(v["plan"]["launched"])
        # the next turn sees the plan; an absent plan field keeps it
        out2 = chat.send(self.store, "s_mod", "yes")
        self.assertIn('"action": "change"', self.store.task_instructions(out2["task"]))
        dispatch(self.store, "s_mod", task_id=out2["task"], provider=turn(out2["task"], "Great, press Launch when ready."))
        self.assertEqual(chat.view(self.store, "s_mod")["plan"]["steps"][0]["card"], "acid_spit")
        launched = chat.launch(self.store, "s_mod")
        self.assertEqual([a["action"] for a in launched["applied"]], ["change"]); self.assertTrue(launched["first"].startswith("s_mod:CHANGE:acid_spit:"))
        self.assertEqual(chat.view(self.store, "s_mod")["messages"][-1]["role"], "system")
        with self.assertRaisesRegex(StateError, "already launched"):
            chat.launch(self.store, "s_mod")

    def test_a_question_is_a_finished_turn_and_a_bad_plan_is_flagged_not_run(self):
        out = chat.send(self.store, "s_mod", "make the door reload")
        res = dispatch(self.store, "s_mod", task_id=out["task"], provider=turn(out["task"], "A door does not reload; did you mean the gun?", None, status="WAITING_USER"))
        self.assertEqual(res["task_state"], "DONE"); self.assertFalse(chat.view(self.store, "s_mod")["thinking"]); self.assertIsNone(chat.view(self.store, "s_mod")["plan"])
        out = chat.send(self.store, "s_mod", "the gun")
        dispatch(self.store, "s_mod", task_id=out["task"], provider=turn(out["task"], "ok", {"result": "x", "steps": [{"step": 1, "action": "animate", "kind": "item", "target": "gem", "anims": [{"name": "reload", "what": "x", "when": "y"}]},
                                                                                                                          {"step": 2, "action": "fly", "target": "x"}]}))
        plan = chat.view(self.store, "s_mod")["plan"]
        self.assertEqual(plan["problems"], ["step 1: 'gem' is not a 3D item (Make it 3D first)", "step 2: unknown action 'fly'"])
        with self.assertRaisesRegex(InputError, "cannot run as written"):
            chat.launch(self.store, "s_mod")
        chat.discard(self.store, "s_mod"); self.assertIsNone(chat.view(self.store, "s_mod")["plan"])
        with self.assertRaisesRegex(StateError, "no plan"):
            chat.launch(self.store, "s_mod")

    def test_cli(self):
        out = cli_dispatch(parser().parse_args(["--state-db", str(self.db), "chat", "s_mod", "hello"]))
        self.assertTrue(out["task"].startswith("s_mod:CHAT:"))
        self.assertEqual(cli_dispatch(parser().parse_args(["--state-db", str(self.db), "chat", "s_mod", "--show"]))["messages"][-1]["text"], "hello")
        with self.assertRaisesRegex(InputError, "Say something"):
            chat.send(self.store, "s_mod", "  ")


if __name__ == "__main__":
    unittest.main()


class Migration(unittest.TestCase):
    def test_an_existing_v8_database_gains_the_chat_table(self):
        import sqlite3, tempfile
        from pathlib import Path
        from mod_orchestra.state import MIGRATIONS, Store
        from contextlib import closing
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "s.sqlite"
        con = self.enterContext(closing(sqlite3.connect(db)))
        for version, _, sql in MIGRATIONS:
            if version > 8:
                break
            for st in (x.strip() for x in sql.split(";")):
                if st:
                    con.execute(st)
        con.execute("PRAGMA user_version=8"); con.commit(); con.close()
        store = Store(db)
        self.assertEqual(store.chat_messages("nope"), [])
        with closing(sqlite3.connect(db)) as reopened:
            self.assertEqual(reopened.execute("PRAGMA user_version").fetchone()[0], 9)
