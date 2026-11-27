"""A worker that stopped to ask gets its answer: the question has a place to be answered, and the answer reaches the next run."""
import json
import unittest

from mod_orchestra import chat
from mod_orchestra.dispatch import MAX_ANSWER, answer_task, build_envelope, dispatch
from mod_orchestra.modmap import request_change
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import StateError
from mod_orchestra.validation import InputError

from test_art_requests import Base, handoff

QUESTION = "Which block should it drop from?"


def asks(task, questions):
    h = json.loads(handoff(task, status="WAITING_USER", card=False).split("```handoff\n")[1].split("\n```")[0])
    h["needs_user"] = questions
    return FakeProvider("```handoff\n" + json.dumps(h) + "\n```")


class AnswerAWorker(Base):
    def waiting(self):
        tid = request_change(self.store, "s_mod", "spitter", "it drops a gem")["task"]
        out = dispatch(self.store, "s_mod", task_id=tid, provider=asks(tid, [QUESTION, "craftctl build s_mod"]))
        self.assertEqual(out["task_state"], "WAITING_USER", out.get("error"))
        return tid

    def test_the_answer_goes_into_the_task_and_the_task_is_ready_again(self):
        tid = self.waiting()
        before = self.store.task_instructions(tid)
        out = answer_task(self.store, tid, "  from the ruby ore,\nonly with a pickaxe  ")
        self.assertEqual((out["state"], out["from"], out["answered"]), ("READY", "WAITING_USER", True)); self.assertEqual(self.task(tid)["state"], "READY")
        brief = self.store.task_instructions(tid)
        self.assertTrue(brief.startswith(before), "the task's own instructions are kept")
        self.assertIn("## The user answered what you asked", brief); self.assertIn("do not ask it again", brief)
        self.assertIn("You asked:\n- " + QUESTION, brief); self.assertIn("Their answer:\nfrom the ruby ore,\nonly with a pickaxe\n", brief)
        self.assertIn("Their answer:\nfrom the ruby ore", build_envelope(self.store, "s_mod", self.task(tid)).extra_instructions, "the next run is given it")
        ev = next(e["payload"] for e in self.store.events("s_mod", 30) if e["kind"] == "TASK_ANSWERED")
        self.assertEqual(ev["task"], tid); self.assertEqual(ev["asked"][0], QUESTION)
        self.assertEqual(dispatch(self.store, "s_mod", task_id=tid, provider=FakeProvider(handoff(tid, card=False)))["task_state"], "DONE")

    def test_a_second_question_gets_a_second_answer(self):
        tid = self.waiting(); answer_task(self.store, tid, "from the ruby ore")
        dispatch(self.store, "s_mod", task_id=tid, provider=asks(tid, ["How many?"]))
        answer_task(self.store, tid, "two")
        brief = self.store.task_instructions(tid)
        self.assertEqual(brief.count("## The user answered what you asked"), 2); self.assertIn("You asked:\n- How many?\nTheir answer:\ntwo", brief)

    def test_what_cannot_be_answered_here_says_so(self):
        tid = self.waiting()
        for bad in ("", "   ", "x" * (MAX_ANSWER + 1)):
            with self.assertRaises(InputError):
                answer_task(self.store, tid, bad)
        self.assertEqual(self.task(tid)["state"], "WAITING_USER", "a refused answer changes nothing")
        with self.assertRaisesRegex(StateError, "Task not found"):
            answer_task(self.store, "s_mod:NOPE", "x")
        ready = request_change(self.store, "s_mod", "gem", "shinier")["task"]
        with self.assertRaisesRegex(StateError, "only a task that stopped to ask"):
            answer_task(self.store, ready, "x")
        talk = chat.send(self.store, "s_mod", "hello")["task"]
        with self.assertRaisesRegex(InputError, "answered in Spec, and the chat in the chat"):
            answer_task(self.store, talk, "x")
        with self.assertRaisesRegex(InputError, "answered in Spec"):
            answer_task(self.store, "s_mod:SPEC", "x")


if __name__ == "__main__":
    unittest.main()
