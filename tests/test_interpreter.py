"""R3 interpreter (v1 criterion 1): proposal validation, questions, answers, approval flow."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import workflow
from mod_orchestra.dispatch import dispatch, orchestrate
from mod_orchestra.interpreter import answer, spec_from_proposal, MAX_QUESTIONS
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import Store, StateError
from mod_orchestra.validation import InputError

PROPOSAL = {"features": [{"kind": "item", "identifier": "sky_crystal", "label": "Sky Crystal"},
                         {"kind": "block", "identifier": "crystal_ore", "label": "Crystal Ore"},
                         {"kind": "block", "identifier": "crystal_block", "label": "Crystal Block"}],
            "tab": "Crystals", "tab_icon": "sky_crystal",
            "recipes": [{"id": "crystal_block", "kind": "shaped", "result": "crystal_block", "pattern": ["CCC", "CCC", "CCC"], "key": {"C": "sky_crystal"}},
                        {"id": "crystal_smelt", "kind": "smelting", "result": "sky_crystal", "ingredients": ["crystal_ore"], "experience": 0.7}],
            "drops": [{"block": "crystal_ore", "item": "sky_crystal", "count_min": 1, "count_max": 2, "fortune": True, "silk_touch": True}],
            "assumptions": ["ore drops 1-2 crystals (vanilla-like)"]}


def handoff(status="WAITING_USER", spec=PROPOSAL, questions=None, task="i_mod:SPEC"):
    h = {"task": task, "status": status, "scope": "interpretation", "changed_files": [], "checks_run": [],
         "evidence": {"level": "NONE", "pointer": "no files"}, "risks": [], "unknowns": [], "needs_user": [], "next_agent": "planner"}
    if spec is not None: h["spec"] = spec
    if questions is not None: h["questions"] = questions
    return "```handoff\n" + json.dumps(h) + "\n```"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name); self.store = Store(base / "state.sqlite")
        p = patch.object(workflow, "PROJECTS", base / "projects"); p.start(); self.addCleanup(p.stop)
        (base / "projects").mkdir()
        self.proj = workflow.new_project(self.store, name="Crystals", mod_id="i_mod", package="com.x.i",
                                         idea="quiero un mod de cristales del cielo: un ore que dropee cristales y un bloque hecho de 9 cristales, con su propia pestaña")

    def spec(self):
        return self.store.project("i_mod")["spec"]


class FreeText(Base):
    def test_unknown_cost_stops_before_a_retry_or_another_run(self):
        from mod_orchestra.dispatch import dispatch_with_retry
        class Unpriced(FakeProvider):
            def run(self, envelope, log_path):
                result = super().run(envelope, log_path)
                result.cost_usd = None
                return result
        for call in (dispatch_with_retry, orchestrate):
            pid = workflow.start_from_idea(self.store, "A crystal named " + call.__name__)["id"]
            worker = Unpriced(handoff(task=pid + ":SPEC", spec=None))
            out = call(self.store, pid, provider=worker)
            self.assertTrue(out["cost_unknown"])
            self.assertEqual(len(worker.envelopes), 1)
            if call is orchestrate:
                self.assertIsNone(out["total_cost_usd"])
                self.assertIn("did not report the cost", out["stopped_because"])

    def test_joint_turn_clarifies_before_content_without_accepting_extras(self):
        from mod_orchestra.provider import _load_agent_definitions
        idea = "RPG with Warrior, Rogue, Wizard and Priest. Powers depend on armor."
        p = workflow.start_from_idea(self.store, idea)
        pid, task = p["id"], p["id"] + ":SPEC"
        self.assertEqual(self.store.runs(pid), [])
        self.store.set_setting(pid, "autopilot", {"approve_spec": True, "generate": True, "build": True})
        question = "Does armor select the class or enhance a permanent choice?"
        reply = "Optional idea for later: a fifth class."
        proposal = json.loads(handoff(task=task, spec=None, questions=[question]).split("\n")[1])
        proposal["reply"] = reply
        worker = FakeProvider("```handoff\n" + json.dumps(proposal) + "\n```")
        out = dispatch(self.store, pid, provider=worker)
        self.assertEqual(out["task_state"], "WAITING_USER", out)
        self.assertEqual(len(worker.envelopes), 1)
        prompt = _load_agent_definitions("interpreter")["interpreter"]["prompt"]
        for skill in ("coordinator", "interpreter", "recipes"):
            self.assertIn("# Preloaded skill: " + skill, prompt)
        self.assertIn("Budget limits dispatches and spending only", worker.envelopes[0].extra_instructions)
        reopened = Store(self.store.path)
        self.assertEqual(reopened.chat_messages(pid)[-1]["text"], reply + "\n" + question)
        self.assertNotIn("fifth", json.dumps(reopened.project(pid)["spec"]))
        with self.assertRaises(StateError):
            workflow.approve_spec(reopened, pid)
        answer(reopened, pid, "Armor selects the class. Keep four.")
        self.assertEqual(len(reopened.runs(pid)), 1)
        classes = ("warrior", "rogue", "wizard", "priest")
        spec = {"materials": [{"identifier": c, "label": c.title(), "ingredient": "minecraft:iron_ingot",
                               "armor": ["helmet", "chestplate", "leggings", "boots"]} for c in classes],
                "behaviors": [{"title": "Armor powers", "description": "A full set grants the class ability.",
                               "acceptance": ["Removing a piece ends the active ability."]}]}
        worker = FakeProvider(handoff(task=task, spec=spec))
        out = orchestrate(reopened, pid, max_cost_usd=0.5, provider=worker)
        self.assertEqual(out["gates"], [])
        self.assertEqual(len(worker.envelopes), 1)
        prompt = worker.envelopes[0].extra_instructions
        self.assertLess(prompt.index(question), prompt.rindex("Keep four."))
        self.assertIn(reply, prompt)
        project = reopened.project(pid)
        self.assertEqual(project["spec_state"], "DRAFT")
        self.assertEqual([m["identifier"] for m in project["spec"]["materials"]], list(classes), out)
        self.assertFalse((Path(p["root"]) / "src").exists())
        self.assertEqual(reopened.approvals(pid), [])


    def test_private_text_is_local_and_simultaneous_answers_cannot_overwrite_one_another(self):
        idea = "token=testCredential12345 A sky crystal. " + "More detail. " * 150 + " api_key=testSecret56789"
        created = workflow.start_from_idea(self.store, idea)
        pid = created["id"]
        worker = FakeProvider(handoff(task=pid + ":SPEC"))
        dispatch(self.store, pid, provider=worker)
        envelope = worker.envelopes[0]
        published = created["name"] + pid + envelope.packet + envelope.extra_instructions
        self.assertNotIn("testcredential", published.lower())
        self.assertNotIn("testsecret", published.lower())
        self.assertEqual(self.store.chat_messages(pid)[0]["text"], idea)

        other = Store(self.store.path)
        save = self.store.replace_spec
        def answer_then_save(*args, **kwargs):
            answer(other, pid, "Green only")
            return save(*args, **kwargs)
        with patch.object(self.store, "replace_spec", answer_then_save), self.assertRaisesRegex(StateError, "draft changed"):
            answer(self.store, pid, "Blue only")
        self.assertEqual(self.store.chat_messages(pid)[-1]["text"], "Green only")
        self.assertNotIn("Blue only", self.store.project(pid)["spec"]["idea"])

    def test_an_answer_racing_approval_or_generation_cannot_publish_a_stale_draft(self):
        # A second UI/request opens the same database after the first read, before the write.
        other = Store(self.store.path)
        task = "i_mod:SPEC"
        dispatch(self.store, "i_mod", provider=FakeProvider(handoff()))
        save = self.store.set_tasks
        def answer_then_save(*args, **kwargs):
            answer(other, "i_mod", "Blue only")
            return save(*args, **kwargs)
        with patch.object(self.store, "set_tasks", answer_then_save), self.assertRaises(StateError):
            workflow.approve_spec(self.store, "i_mod")
        self.assertEqual(self.store.project("i_mod")["spec_state"], "DRAFT")
        self.assertEqual(self.store.lease_info(task)["state"], "READY")

        dispatch(self.store, "i_mod", provider=FakeProvider(handoff()))
        workflow.approve_spec(self.store, "i_mod")
        claim = self.store.claim
        def answer_then_claim(*args, **kwargs):
            answer(other, "i_mod", "Also yellow")
            return claim(*args, **kwargs)
        with patch.object(self.store, "claim", answer_then_claim), patch.object(workflow, "generate") as generator:
            with self.assertRaisesRegex(StateError, "approval required"):
                workflow.generate_project(self.store, "i_mod")
            generator.assert_not_called()
        self.assertTrue(self.store.project("i_mod")["spec_pending"])

        dispatch(self.store, "i_mod", provider=FakeProvider(handoff()))
        workflow.approve_spec(self.store, "i_mod")
        def try_changes_while_generating(*args):
            with self.assertRaisesRegex(StateError, "generation has started"):
                answer(other, "i_mod", "And orange")
            with self.assertRaisesRegex(StateError, "generation has started"):
                workflow.plan_project(other, "i_mod")
            raise OSError("test interruption")
        with patch.object(workflow, "generate", try_changes_while_generating), self.assertRaises(OSError):
            workflow.generate_project(self.store, "i_mod")
        self.assertNotIn("orange", self.spec()["idea"])
        answer(other, "i_mod", "After interruption")
        self.assertEqual(self.store.project("i_mod")["spec_state"], "DRAFT")

    def test_draft_conversation_resumes_through_interpretation_approval_and_generation(self):
        from mod_orchestra import chat
        idea = "A sky crystal. " + "More detail. " * 160 + "End of original idea."
        created = workflow.start_from_idea(self.store, idea)
        pid, root = created["id"], Path(created["root"])
        task = pid + ":SPEC"
        draft = Store(self.store.path)
        with self.assertRaisesRegex(StateError, "Interpret the latest message"):
            workflow.approve_spec(draft, pid)
        worker = FakeProvider(handoff(task=task, questions=["How many crystals?"]))
        dispatch(draft, pid, task_id=task, provider=worker)
        self.assertIn(idea, worker.envelopes[0].extra_instructions)
        self.assertFalse(draft.project(pid)["spec_pending"])
        self.assertEqual(draft.chat_messages(pid)[-1]["text"], "How many crystals?")
        with self.assertRaisesRegex(StateError, "Open questions"):
            workflow.approve_spec(draft, pid)
        answer(draft, pid, "Nine per block.")
        reopened = Store(draft.path)
        self.assertTrue(reopened.project(pid)["spec_pending"])
        with self.assertRaisesRegex(StateError, "Interpret the latest message"):
            workflow.approve_spec(reopened, pid)
        worker = FakeProvider(handoff(task=task))
        dispatch(reopened, pid, task_id=task, provider=worker)
        self.assertIn("How many crystals?", worker.envelopes[0].extra_instructions)
        self.assertIn("Nine per block.", worker.envelopes[0].extra_instructions)
        self.assertEqual([m["role"] for m in reopened.chat_messages(pid)], ["user", "interpreter", "user", "system"])
        self.assertIn("Sky Crystal", reopened.chat_messages(pid)[-1]["text"])
        self.assertFalse((root / "src").exists())
        workflow.approve_spec(reopened, pid)
        answer(reopened, pid, "Make the crystals blue.")
        self.assertEqual(reopened.project(pid)["spec_state"], "DRAFT")
        with self.assertRaises(StateError):
            workflow.generate_project(reopened, pid)
        dispatch(reopened, pid, task_id=task, provider=FakeProvider(handoff(task=task)))
        workflow.approve_spec(reopened, pid)
        workflow.generate_project(reopened, pid)
        self.assertEqual(workflow.summary(reopened, pid)["version"], created["version"])
        self.assertEqual(chat.view(reopened, pid)["messages"][0]["text"], idea)
        post = chat.send(reopened, pid, "Change the recipe.")
        self.assertIn(":CHAT:", post["task"])
        self.assertIn("Make the crystals blue.", reopened.task_instructions(post["task"]))
        with self.assertRaises(StateError):
            answer(reopened, pid, "too late")
        (root / "gradle.properties").write_text("version=1.2.3\n", encoding="utf8")
        self.assertEqual(workflow.summary(reopened, pid)["version"], "1.2.3")

    def test_failure_and_busy_draft_keep_the_users_words(self):
        created = workflow.start_from_idea(self.store, "星")
        pid = created["id"]
        task = pid + ":SPEC"
        self.assertTrue(self.store.claim(task, "busy"))
        with self.assertRaisesRegex(StateError, "running"):
            answer(self.store, pid, "Do not race a worker.")
        lease = self.store.lease_info(task)
        self.store.release(task, "busy", lease["version"], "stopped")
        dispatch(self.store, pid, task_id=task, provider=FakeProvider("invalid handoff"))
        self.assertTrue(self.store.project(pid)["spec_pending"])
        self.assertEqual([m["text"] for m in self.store.chat_messages(pid)], ["星"])
        self.assertFalse((Path(created["root"]) / "src").exists())
        with self.assertRaises(InputError):
            answer(self.store, pid, "x" * 4001)
        answer(self.store, pid, "A star made of sky crystals.")
        self.assertEqual(next(t["state"] for t in self.store.tasks(pid) if t["id"] == task), "READY")
        self.assertEqual(len(self.store.chat_messages(pid)), 2)

    def test_free_text_idea_is_accepted_with_an_open_question(self):
        self.assertEqual(self.spec()["features"], [])
        self.assertTrue(any("interpreter" in q for q in self.spec()["questions"]))
        with self.assertRaisesRegex(StateError, "Open questions remain"):
            workflow.approve_spec(self.store, "i_mod")

    def test_grammar_ideas_still_work_without_an_agent(self):
        workflow.new_project(self.store, name="G", mod_id="g_mod", package="com.x.g", idea="items: gem; blocks: ore; tab: Gems")
        workflow.approve_spec(self.store, "g_mod")
        self.assertEqual(self.store.project("g_mod")["spec_state"], "APPROVED")


class Proposal(Base):
    def test_rejection_hint_is_only_for_the_immediate_choice_retry(self):
        task = "i_mod:SPEC"
        persistent = "Preserve the original colors."
        with self.store.tx() as con:
            con.execute("INSERT INTO task_instructions VALUES(?,?)", (task, persistent))
        choice = {"kind": "decision", "question": "Where does the ore appear?",
                  "a": "Mountains", "b": "Caves", "both": True}

        def ask(options):
            data = json.loads(handoff(spec=None).split("\n")[1]) | {"choice": options}
            worker = FakeProvider("```handoff\n" + json.dumps(data) + "\n```")
            result = dispatch(self.store, "i_mod", task_id=task, provider=worker)
            return result["task_state"], worker.envelopes[0].extra_instructions

        self.assertEqual(ask(choice | {"b": "Mountains"})[0], "FAILED")
        state, prompt = ask(choice)
        self.assertEqual(state, "WAITING_USER")
        self.assertIn("PREVIOUS ATTEMPT REJECTED", prompt)
        self.assertNotIn("goes INSIDE", prompt)
        self.assertEqual(self.store.task_instructions(task), persistent)
        answer(self.store, "i_mod", "Caves")
        worker = FakeProvider(handoff())
        dispatch(self.store, "i_mod", task_id=task, provider=worker)
        self.assertNotIn("PREVIOUS ATTEMPT REJECTED", worker.envelopes[0].extra_instructions)
        self.assertIn(persistent, worker.envelopes[0].extra_instructions)

    def test_answer_before_retry_clears_rejection(self):
        task = "i_mod:SPEC"
        dispatch(self.store, "i_mod", task_id=task, provider=FakeProvider(handoff(spec=None)))
        self.assertIn("PREVIOUS ATTEMPT REJECTED", self.store.task_instructions(task))
        answer(self.store, "i_mod", "Only in caves")
        self.assertFalse(self.store.task_instructions(task))

    def test_legacy_spec_only_correction_never_reaches_a_new_turn(self):
        task = "i_mod:SPEC"
        old = ("PREVIOUS ATTEMPT REJECTED BY THE CONTROLLER: old rejection\n"
               "Fix exactly that. The `spec` object goes INSIDE the ```handoff JSON block.")
        with self.store.tx() as con:
            con.execute("INSERT INTO task_instructions VALUES(?,?)", (task, old))
        worker = FakeProvider(handoff())
        dispatch(self.store, "i_mod", task_id=task, provider=worker)
        self.assertNotIn("old rejection", worker.envelopes[0].extra_instructions)

    def test_valid_proposal_becomes_the_draft_spec_and_waits_for_approval(self):
        fake = FakeProvider(handoff())
        out = dispatch(self.store, "i_mod", task_id="i_mod:SPEC", provider=fake)
        self.assertIn("interpreter", fake.envelopes[0].extra_instructions)
        self.assertEqual(out["task_state"], "WAITING_USER")
        self.assertEqual(out["handoff"]["needs_user"], [], "approving is a button in the tool: the user is handed no command")
        s = self.spec()
        self.assertEqual([f["identifier"] for f in s["features"]], ["sky_crystal", "crystal_ore", "crystal_block"])
        self.assertEqual(s["tab"], "Crystals"); self.assertEqual(len(s["recipes"]), 2); self.assertEqual(s["questions"], [])
        self.assertEqual(self.store.project("i_mod")["spec_state"], "DRAFT")
        # approval closes the parked SPEC task and unblocks the board
        workflow.approve_spec(self.store, "i_mod")
        self.assertEqual(next(t["state"] for t in self.store.tasks("i_mod") if t["id"] == "i_mod:SPEC"), "DONE")
        self.assertEqual(self.store.project("i_mod")["spec_state"], "APPROVED")
        self.assertTrue(any(t["id"] == "i_mod:SCAFFOLD" and t["state"] == "READY" for t in self.store.tasks("i_mod")))

    def test_questions_are_surfaced_and_answers_reopen_the_task(self):
        qs = ["Should the ore require an iron pickaxe?", "How many crystals per block: 4 or 9?"]
        out = dispatch(self.store, "i_mod", task_id="i_mod:SPEC", provider=FakeProvider(handoff(questions=qs)))
        self.assertEqual(out["task_state"], "WAITING_USER")
        self.assertTrue(out["handoff"]["needs_user"][0].startswith("Should"), "the question itself, in words"); self.assertFalse(any("craftctl" in n for n in out["handoff"]["needs_user"]))
        with self.assertRaisesRegex(StateError, "Open questions remain"):
            workflow.approve_spec(self.store, "i_mod")
        res = answer(self.store, "i_mod", "no pickaxe requirement; 9 per block")
        self.assertIn("[user answer] no pickaxe requirement", self.spec()["idea"]); self.assertEqual(self.spec()["questions"], [])
        self.assertEqual(next(t["state"] for t in self.store.tasks("i_mod") if t["id"] == "i_mod:SPEC"), "READY")
        self.assertIn("craftctl dispatch i_mod --task i_mod:SPEC", res["next"])

    def test_too_many_questions_or_bad_spec_fail_the_run(self):
        out = dispatch(self.store, "i_mod", task_id="i_mod:SPEC", provider=FakeProvider(handoff(questions=["a?", "b?", "c?", "d?"])))
        self.assertEqual(out["task_state"], "FAILED"); self.assertIn(f"limit is {MAX_QUESTIONS}", out["error"])
        # first rejection: auto-retried with the reason in the packet (the task is READY again, no human needed)
        self.assertEqual(out["auto_retry"]["attempt"], 1)
        self.assertEqual(next(t["state"] for t in self.store.tasks("i_mod") if t["id"] == "i_mod:SPEC"), "READY")
        self.assertIn("PREVIOUS ATTEMPT REJECTED", self.store.task_instructions("i_mod:SPEC"))
        bad = dict(PROPOSAL, recipes=[{"id": "x1", "kind": "shaped", "result": "crystal_block", "pattern": ["CC", "CCC"], "key": {"C": "sky_crystal"}}])
        fake = FakeProvider(handoff(spec=bad))
        out = dispatch(self.store, "i_mod", task_id="i_mod:SPEC", provider=fake)
        self.assertIn("PREVIOUS ATTEMPT REJECTED", fake.envelopes[0].extra_instructions)
        self.assertEqual(out["task_state"], "FAILED"); self.assertIn("same width", out["error"])
        self.assertNotIn("auto_retry", out, "second rejection stops: a human looks")
        self.assertEqual(self.spec()["features"], [], "a rejected proposal must not touch the stored spec")

    def test_orchestrate_survives_one_format_failure(self):
        calls = {"n": 0}
        class Flaky(FakeProvider):
            def run(self, envelope, log_path):
                calls["n"] += 1
                self.reply = handoff(spec=None) if calls["n"] == 1 else handoff()
                return super().run(envelope, log_path)
        out = orchestrate(self.store, "i_mod", max_runs=4, provider=Flaky(""))
        self.assertEqual([r["task_state"] for r in out["runs"]], ["FAILED", "WAITING_USER"])
        self.assertIn("approve the current draft", out["stopped_because"])

    def test_proposal_cannot_change_identity_fields(self):
        cur = self.spec()
        spec = spec_from_proposal(cur, dict(PROPOSAL, mod_id="evil", package="com.evil", name="Evil"))
        self.assertEqual((spec.mod_id, spec.package, spec.name), ("i_mod", "com.x.i", "Crystals"))

    def test_mobs_and_gear_only_proposal_is_accepted_and_keeps_body_plan(self):
        """The Grokos shape: no free items/blocks, hostile mobs plus a material set; body_plan chosen by the agent survives."""
        proposal = {"features": [], "mobs": [{"identifier": "tall_groko", "label": "Tall Groko", "behavior": "hostile", "health": 24, "speed": 0.28, "width": 0.7,
                                              "height": 2.4, "attack_damage": 5, "drops": [{"item": "groko_tribe_sword", "count_min": 1, "count_max": 1, "chance": 0.25}],
                                              "body_plan": "biped", "egg_colors": [1, 2], "spawn": None}],
                    "materials": [{"identifier": "groko_tribe", "label": "Groko Tribe", "ingredient": "minecraft:iron_ingot", "tools": ["sword"], "armor": ["helmet"],
                                   "recipes": False}]}
        spec = spec_from_proposal(self.spec(), proposal)
        self.assertEqual([m.body_plan for m in spec.mobs], ["biped"]); self.assertEqual(spec.features, [])

    def test_prompt_teaches_body_plan(self):
        from mod_orchestra.interpreter import SPEC_INSTRUCTIONS as text
        for needle in ("body_plan", "humanoids", "biped"):
            self.assertIn(needle, text)

    def test_proposal_without_features_is_rejected(self):
        with self.assertRaisesRegex(InputError, "no items, blocks, mobs"):
            spec_from_proposal(self.spec(), {"features": []})

    def test_orchestrate_runs_spec_first_and_stops_for_the_user(self):
        out = orchestrate(self.store, "i_mod", max_runs=3, provider=FakeProvider(handoff()))
        self.assertEqual(len(out["runs"]), 1); self.assertEqual(out["runs"][0]["task"], "i_mod:SPEC")
        self.assertIn("approve the current draft", out["stopped_because"])


if __name__ == "__main__":
    unittest.main()


class Suite(unittest.TestCase):
    def test_suite_scores_prompts_with_fake_provider(self):
        from mod_orchestra.suite import run_suite, score
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        base = Path(tmp.name); store = Store(base / "state.sqlite")
        prompts = base / "prompts"; prompts.mkdir()
        (prompts / "01.json").write_text(json.dumps({"name": "01_a_case", "idea": "crystals please", "expect": {"min_items": 1, "min_blocks": 2, "tab": True, "max_questions": 0}}))
        (prompts / "02.json").write_text(json.dumps({"name": "02_b_case", "idea": "dragon boss", "expect": {"min_items": 1, "unknown_mentions": "dragon", "max_questions": 3}}))
        with patch.object(workflow, "PROJECTS", base / "projects"):
            (base / "projects").mkdir()
            class Echo(FakeProvider):
                def run(self, envelope, log_path):
                    self.reply = handoff(task=envelope.task_id); return super().run(envelope, log_path)
            out = run_suite(store, provider=Echo(""), prompts_dir=prompts)
        self.assertEqual(out["total"], 2); self.assertTrue(out["results"][0]["pass"])
        self.assertFalse(out["results"][1]["pass"]); self.assertIn("'dragon' not surfaced", out["results"][1]["fails"][0])
        self.assertTrue(Path(out["written"]).is_file())
        self.assertEqual(score({"min_items": 5}, {"features": []}, {}, []), ["items 0 < 5"])
