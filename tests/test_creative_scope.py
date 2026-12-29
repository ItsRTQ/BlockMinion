"""Planning with simulated CLI responses. No paid calls, builds or client launches."""
import json

from mod_orchestra import chat, conversation, creative, workflow
from mod_orchestra.dispatch import dispatch
from mod_orchestra.interpreter import answer
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError
from test_art_requests import Base as Generated
from test_interpreter import Base as Draft, PROPOSAL, handoff


CHOICE = {"kind": "decision", "question": "What grants powers?", "a": "A chosen class",
          "b": "Your equipment", "both": True}


def provider(task, **fields):
    raw = json.loads(handoff(task=task, spec=None).splitlines()[1])
    raw.update(fields)
    return FakeProvider("```handoff\n" + json.dumps(raw) + "\n```")


def set_scope(store, pid, level):
    revision = conversation.turn_state(store, pid)["pending_revision"]
    return conversation.change_scope(store, pid, {"revision": revision, "creative_scope": level})


class DraftScope(Draft):
    def test_first_line_selection_and_notes_are_respected(self):
        for answer_text, cost, conflict in [
            ("A\nKeep the ring blue", "spends 50 energy", True),
            ("label\nKeep the ring blue", "spends 50 energy", True),
            ("A\nActually allow energy too", "spends 50 energy", False),
            ("Both\nKeep the ring blue", "spends 50 energy", False),
            ("A\nKeep the ring blue", "costs 8 durability per cast", True),
            ("label\nKeep the ring blue", "costs 8 durability per cast", True),
            ("B\nKeep the ring blue", "costs 8 durability per cast", False),
        ]:
            with self.subTest(answer=answer_text, cost=cost):
                idea = "Add an energy barrier" + (" with cooldown" if "durability" in cost else "")
                pid = workflow.start_from_idea(self.store, idea)["id"]
                proposal = {"assumptions": ["The barrier " + cost]}
                choice = creative.clarify(self.store, pid, {}, proposal=proposal)
                self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
                self.store.chat_add(pid, "user", answer_text.replace("label", choice["a"]))
                if conflict:
                    with self.assertRaises(creative.DecisionConflict):
                        creative.clarify(self.store, pid, {}, proposal=proposal)
                else:
                    self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=proposal))

    def test_draft_fallback_keeps_previous_content_and_blocks_approval(self):
        pid = workflow.start_from_idea(self.store, "Add a crystal")["id"]
        task = pid + ":SPEC"
        dispatch(self.store, pid, task_id=task, provider=provider(task, spec=PROPOSAL))
        answer(self.store, pid, "Dale una barrera de energía al escudo.")
        before = self.store.project(pid)["spec"]
        premature = {"assumptions": ["La barrera consume 50 de energía."]}
        worker = provider(task, spec=premature, reply="Ya está todo listo.")
        out = dispatch(self.store, pid, task_id=task, provider=worker)
        self.assertEqual(out["task_state"], "WAITING_USER")
        message = self.store.chat_messages(pid)[-1]
        choice = message["meta"]["choice"]
        self.assertEqual(message["text"], choice["question"])
        self.assertIn("energía", choice["b"])
        self.assertTrue(choice["both"])
        self.assertEqual(self.store.project(pid)["spec"], before | {"questions": [choice["question"]]})
        with self.assertRaisesRegex(StateError, "Open questions"):
            workflow.approve_spec(self.store, pid)
        answer(self.store, pid, choice["a"])
        worker = provider(task, spec=premature)
        out = dispatch(self.store, pid, task_id=task, provider=worker)
        self.assertEqual(out["task_state"], "WAITING_USER")
        self.assertNotIn("auto_retry", out)
        self.assertIn("sin ese coste", self.store.chat_messages(pid)[-1]["text"])

    def test_material_tradeoffs_and_explicit_requests(self):
        for request, proposed, kind in [
            ("Add RPG XP levels", "Replace vanilla XP", "Minecraft XP"),
            ("Add separate RPG XP levels", "Separate vanilla XP", None),
            ("Add four classes with powers", "Armor determines powers", "powers"),
            ("Make my existing energy barrier green", "Change barrier color", None),
            ("Make my existing energy barrier blue", "Recolor the barrier blue, keep cooldown and damage unchanged", None),
            ("Add a blue particle ring to my existing energy barrier", "Give the barrier blue particles", None),
            ("Give my shield an energy barrier with a 10s cooldown", "Barrier must spend 50 energy", "resource"),
            ("Give my shield an energy barrier with a 10s cooldown", "Barrier must not spend energy", None),
            ("Add a personal aircraft", "Flying consumes 2 fuel per second", "resource"),
            ("Add a personal aircraft", "Craft from 2 fuel cells", None),
            ("Give my shield an energy barrier with no energy cost", "Do not spend energy on the barrier", None),
            ("Give my shield an energy barrier with a cooldown", "Add a cooldown to the barrier", None),
            ("Add a spell with a cooldown", "Each spell costs 8 durability", "wear"),
            ("Recolor the barrier. Preserve all other abilities, effects and costs.",
             "Keep existing abilities, cooldowns and recipes.", None),
            ("Improve my existing ability.",
             "Keep normal blocking with a 15s cooldown for the ability.", "limit"),
            ("Improve my existing ability.",
             "Keep all abilities and recipes unchanged and spend 15 energy per use.", "limit"),
            ("Mejora la habilidad. Conserva su color y añade una recarga de 15 segundos.",
             "Incluye una recarga para la habilidad.", None),
            ("Improve my spell.",
             "Keep the old animation and put the spell on a 15-second cooldown.", "limit"),
            ("Mejora mi habilidad.",
             "Mantén el color y pon la habilidad en recarga durante 15 segundos.", "limitar"),
            ("Improve my spell.",
             "Keep the color, impose a cooldown on the spell and leave damage unchanged.", "limit"),
            ("Improve my spell.",
             "Keep the spell's old animation, the spell now has a cooldown.", "limit"),
            ("Improve my spell and put it on a 15-second cooldown.",
             "Keep the original color and put the spell on a 15-second cooldown.", None),
            ("Improve my spell.", "Keep the spell’s 15-second cooldown unchanged.", None),
            ("Improve my spell.", "Keep the Alien Shield's cooldown unchanged.", None),
            ("Improve my spell.", "Recolor the spell. Keep the Alien Shield's cooldown unchanged.", None),
            ("Mejora mi habilidad.", "Mantén la recarga de 15 segundos sin cambios. Mejora la habilidad.", None),
            ("Improve my spell.",
             "Keep the spell's color and increase the Alien Shield's cooldown.", "limit"),
            ("Mejora la durabilidad del escudo. Conserva todas las habilidades.",
             "Mantén las habilidades, la recarga y las recetas sin cambios.", None),
            ("Add a new spell. Keep the shield's cooldown and damage unchanged.",
             "Keep the shield's cooldown unchanged, but add a cooldown for the new spell.", "limit"),
            ("Preserve existing abilities, cooldowns and recipes. Add an energy barrier.",
             "Create the energy barrier.", "limit"),
            ("Improve my shield, preserve existing abilities.",
             "Keep existing abilities, add a 15s cooldown and leave recipes unchanged.", "limit"),
            ("Mejora mi habilidad y mantén la recarga actual sin cambios.",
             "Conserva la recarga original y añade un coste de energía a la habilidad.", "limitar"),
            ("Add a spell and keep the shield unchanged.",
             "Keep the old ability, cooldown and recipe unchanged. Each spell spends 10 energy.", "limit"),
        ]:
            with self.subTest(request=request, proposed=proposed):
                pid = workflow.start_from_idea(self.store, request)["id"]
                choice = creative.clarify(self.store, pid, {}, proposal={"assumptions": [proposed]})
                if kind:
                    self.assertIn(kind, choice["question"])
                else:
                    self.assertIsNone(choice)

    def test_scope_is_per_project_and_invalidates_old_consultations_only(self):
        pid = workflow.start_from_idea(self.store, "Four RPG classes")["id"]
        state = conversation.turn_state(self.store, pid)
        self.assertEqual(state["creative_scope"], "medium")
        before = self.store.chat_messages(pid)
        self.store.set_setting(pid, "autopilot", {"max_cost_usd": 0.75})
        updated = set_scope(self.store, pid, "custom")
        self.assertNotEqual(updated["pending_revision"], state["pending_revision"])
        self.assertEqual(creative.scope(Store(self.store.path), pid), "custom")
        self.assertEqual(creative.scope(self.store, "i_mod"), "medium")
        self.assertEqual(self.store.chat_messages(pid), before)
        self.assertEqual(self.store.runs(pid), [])
        self.assertEqual(self.store.approvals(pid), [])
        self.assertEqual(self.store.get_setting(pid, "autopilot"), {"max_cost_usd": 0.75})
        with self.assertRaisesRegex(StateError, "conversation changed"):
            conversation.change_scope(self.store, pid, {"revision": state["pending_revision"], "creative_scope": "minimal"})
        with self.assertRaisesRegex(StateError, "conversation changed"):
            conversation.prepare_send(self.store, pid, {"request_id": "test_scope_changed", "provider": "fake",
                                      "revision": state["pending_revision"]}, FakeProvider(""))
        for level in ("extra", "Medium", True, []):
            with self.assertRaises(InputError):
                set_scope(self.store, pid, level)

    def test_draft_choice_waits_and_preserves_both_outcomes_in_the_next_prompt(self):
        pid = workflow.start_from_idea(self.store, "Four RPG classes")["id"]
        task = pid + ":SPEC"
        worker = provider(task, choice=CHOICE, spec=PROPOSAL)
        out = dispatch(self.store, pid, task_id=task, provider=worker)
        self.assertEqual(out["task_state"], "WAITING_USER", out)
        self.assertIn("Creative scope: medium", worker.envelopes[0].extra_instructions)
        self.assertEqual(self.store.project(pid)["spec"]["features"], [])
        self.assertEqual(self.store.project(pid)["spec"]["questions"], [CHOICE["question"]])
        self.assertEqual(Store(self.store.path).chat_messages(pid)[-1]["meta"]["choice"], CHOICE)
        with self.assertRaisesRegex(StateError, "Open questions"):
            workflow.approve_spec(self.store, pid)
        set_scope(self.store, pid, "custom")
        answer(self.store, pid, "B, and keep the original four")
        worker = provider(task, spec=PROPOSAL)
        dispatch(self.store, pid, task_id=task, provider=worker)
        prompt = worker.envelopes[0].extra_instructions
        self.assertIn("Creative scope: custom", prompt)
        self.assertIn("A: A chosen class | B: Your equipment", prompt)
        self.assertIn("B, and keep the original four", prompt)
        self.assertEqual(self.store.approvals(pid), [])

    def test_scope_limits_structured_suggestions_without_limiting_required_choices(self):
        pid = workflow.start_from_idea(self.store, "Four RPG classes")["id"]
        optional = {"choice": CHOICE | {"kind": "optional"}}
        dispatch(self.store, pid, task_id=pid + ":SPEC", provider=provider(pid + ":SPEC", **optional))
        self.assertFalse(self.store.chat_messages(pid)[-1]["meta"]["choice"]["both"])
        self.assertIn("offer no more", creative.instructions(self.store, pid))
        for level in ("medium", "minimal"):
            set_scope(self.store, pid, level)
            with self.assertRaises(InputError):
                creative.read_choice(self.store, pid, optional)
            self.assertEqual(creative.read_choice(self.store, pid, {"choice": CHOICE}), CHOICE)
        set_scope(self.store, pid, "custom")
        self.assertTrue(creative.read_choice(self.store, pid, optional)["both"])


class ProjectScope(Generated):
    def test_gear_comparison_does_not_ask_how_to_limit_an_unchanged_ability(self):
        pid = "s_mod"
        prompt = ("Plan two independent changes for Ovis Moon. Raise the Ovis Sword’s normal attack damage "
                  "by 2, and increase the durability of both the Alien Shield and Moon Sentinel Shield by 20%. "
                  "Give each change its own outcome and separate step. Preserve all other items, costs, recipes "
                  "and abilities. No extra features.")
        plan = {"steps": [
            {"action": "feature", "title": "Sword", "text": "Increase sword damage by 2."},
            {"action": "feature", "title": "Shields", "text": "Increase shield durability by 20%. "
             "Keep existing abilities, cooldowns and recipes unchanged."}]}
        for level in creative.RULES:
            with self.subTest(level=level):
                set_scope(self.store, pid, level)
                task = chat.send(self.store, pid, prompt)["task"]
                worker = provider(task, status="DONE", plan=plan)
                dispatch(self.store, pid, task_id=task, provider=worker)
                view = chat.view(self.store, pid)
                self.assertNotIn("choice", view["messages"][-1]["meta"])
                self.assertEqual(len(view["plan"]["steps"]), 2)
                self.assertIsNone(view["plan"]["launched"])
                self.assertEqual(len(worker.envelopes), 1)
                chat.discard(self.store, pid)

    def test_explanatory_question_preserves_choice_even_if_worker_plans(self):
        pid = "s_mod"
        proposal = {"steps": [{"action": "feature", "title": "Energy barrier",
                               "text": "Use a 15 second cooldown."}]}

        def turn(text, **fields):
            task = chat.send(self.store, pid, text)["task"]
            dispatch(self.store, pid, task_id=task, provider=provider(task, status="DONE", **fields))
            return chat.view(self.store, pid)

        first = turn("Give my Alien Shield an energy barrier", plan=proposal)
        question = first["messages"][-1]["meta"]["choice"]["question"]
        explanation = "It is a wait between uses."
        second = turn("What does a cooldown mean?", reply=explanation)
        self.assertIn(explanation, second["messages"][-1]["text"])
        self.assertEqual(second["messages"][-1]["meta"]["choice"]["question"], question)
        third = turn("¿Qué significa esto?", reply="Listo", plan=proposal)
        self.assertIsNone(third["plan"])
        self.assertEqual(third["messages"][-1]["text"], question)
        self.assertEqual(third["messages"][-1]["meta"]["choice"]["question"], question)
        fourth = turn("I prefer a timer with no energy cost", plan=proposal)
        self.assertIsNotNone(fourth["plan"])

    def test_review_of_pending_ovis_plan_checks_only_new_costs(self):
        pid = "s_mod"
        charge = "spends 50 energy and 8 shield durability (respecting Unbreaking)"

        def plan(details):
            return {"steps": [{"action": "feature", "title": "Energy barrier",
                               "text": f"Keep normal blocking with a 15s cooldown. {details}"}]}

        original = plan("Support an unspecified energy cost parameter.")
        chat.receive(self.store, pid, pid + ":CHAT:0", {"plan": original})
        original = chat.current_plan(self.store, pid)
        proposed = plan("Each cast " + charge)

        def ask(text):
            task = chat.send(self.store, pid, text)["task"]
            dispatch(self.store, pid, task_id=task, provider=provider(task, plan=proposed, status="DONE"))
            view = chat.view(self.store, pid)
            self.assertEqual(view["plan"]["steps"], original["steps"])
            return view

        first = ask("Review the current plan for vanilla conflicts and revise it.")
        self.assertIn("resource", first["messages"][-1]["meta"]["choice"]["question"])
        self.assertIsNone(first["review"]["candidate"])
        second = ask("B")
        self.assertIn("wear", second["messages"][-1]["meta"]["choice"]["question"])
        self.assertIsNone(second["review"]["candidate"])
        third = ask("B")
        self.assertIsNotNone(third["review"]["candidate"])

    def test_existing_or_explicitly_requested_costs_do_not_interrupt_review(self):
        pid = "s_mod"
        charge = "spends 50 energy and 8 shield durability"
        proposal = {"steps": [{"action": "feature", "title": "Energy barrier", "text": "Each cast " + charge}]}
        self.store.chat_add(pid, "user", "Review the plan for vanilla conflicts.")
        self.store.set_setting(pid, chat.PLAN_KEY, proposal)
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=proposal))
        self.store.set_setting(pid, chat.PLAN_KEY, {"result": "Energy barrier with a 15s cooldown."})
        self.store.chat_add(pid, "user", "Make sure each cast " + charge)
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=proposal))

    def test_ovis_barrier_energy_and_cooldown_do_not_approve_shield_wear(self):
        pid = "s_mod"
        charge = "spends 50 energy and 8 shield durability (respecting Unbreaking)"

        def ask(text, cost=charge):
            task = chat.send(self.store, pid, text)["task"]
            plan = {"steps": [{"action": "feature", "title": "Energy barrier",
                               "text": f"Each activation {cost} and starts a cooldown."}]}
            dispatch(self.store, pid, task_id=task, provider=provider(task, plan=plan, status="DONE"))
            return chat.view(self.store, pid)

        first = ask("Give my Alien Shield an energy barrier")
        self.assertTrue(first["messages"][-1]["meta"]["choice"]["both"])
        second = ask("Both")
        self.assertIsNone(second["plan"])
        self.assertEqual(second["messages"][-1]["meta"]["choice"]["a"], "Keep normal wear.")
        rejected = ask("Keep normal wear.")
        self.assertIsNone(rejected["plan"])
        self.assertIn("normal wear", rejected["messages"][-1]["text"])
        corrected = ask("Revise it", "spends 50 energy with no extra durability cost")
        self.assertIsNotNone(corrected["plan"])

    def test_worker_choice_bare_answer_and_rejection_survive_scope_change(self):
        pid = "s_mod"
        task = chat.send(self.store, pid, "Give my shield an energy barrier")["task"]
        offered = CHOICE | {"question": "How does it recharge?", "a": "Cooldown only", "b": "Spend energy"}
        dispatch(self.store, pid, task_id=task, provider=provider(task, choice=offered, status="DONE"))
        set_scope(self.store, pid, "custom")
        chat.send(self.store, pid, "A")
        accepted = {"steps": [{"text": "Use a cooldown for the energy barrier."}]}
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=accepted))
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {}, proposal={"result": "Barrier requires 20 energy."})
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {"choice": offered}, proposal=None)

    def test_existing_shield_cost_is_not_a_new_charge(self):
        chat.send(self.store, "s_mod", "Cooldown only. No extra wear.")
        preserved = ("Add the Moon Shield without modifying AlienShieldItem or changing "
                     "ovis_moon:alien_shield's stats, energy cost, durability cost, cooldown, particles, "
                     "recipes, models, or textures")
        def check(text):
            return creative.clarify(self.store, "s_mod", {}, proposal={"result": text})

        self.assertIsNone(check(preserved + ". Configure it with zero energy pool usage (energyCost = 0)."))
        self.assertIsNone(check("Preserve Alien Shield’s energy cost and durability cost."))
        with self.assertRaises(creative.DecisionConflict):
            check("Preserve Alien Shield’s energy cost and add a durability cost.")
        for charge in (", but each cast spends 50 energy.", " and add an energy cost."):
            with self.subTest(charge=charge), self.assertRaises(creative.DecisionConflict):
                check(preserved + charge)

    def test_material_limit_before_plan_without_an_extra_call(self):
        pid = "s_mod"
        set_scope(self.store, pid, "minimal")
        plan = {"result": "Energy barrier", "steps": [
            {"action": "feature", "title": "Energy barrier", "text": "Each cast costs 50 energy."}]}

        def ask(text):
            task = chat.send(self.store, pid, text)["task"]
            worker = provider(task, reply="Ready to launch!", plan=plan, status="DONE")
            dispatch(self.store, pid, task_id=task, provider=worker)
            self.assertEqual(len(worker.envelopes), 1)
            return chat.view(self.store, pid)

        first = ask("Give my Alien Shield an energy barrier")
        self.assertIsNone(first["plan"])
        message = first["messages"][-1]
        choice = message["meta"]["choice"]
        self.assertTrue(choice["fallback"])
        self.assertTrue(choice["both"])
        self.assertIn("cooldown", choice["a"])
        self.assertEqual(message["text"], choice["question"])
        second = ask(choice["a"])
        self.assertIsNone(second["plan"])
        self.assertIn("without that cost", second["messages"][-1]["text"])
        self.assertIsNotNone(ask("Actually allow energy too")["plan"])

    def test_open_question_suppresses_a_competing_plan_and_stays_in_context(self):
        pid = "s_mod"
        task = chat.send(self.store, pid, "Add class powers")["task"]
        set_scope(self.store, pid, "minimal")
        plan = {"result": "Extra power", "steps": [{"step": 1, "action": "change", "card": "acid_spit", "text": "faster"}]}
        worker = provider(task, choice=CHOICE, reply="One decision.", plan=plan, status="DONE")
        result = dispatch(self.store, pid, task_id=task, provider=worker)
        self.assertEqual(result["task_state"], "DONE", result)
        self.assertIn("Creative scope: minimal", worker.envelopes[0].extra_instructions)
        view = chat.view(self.store, pid)
        self.assertEqual(view["messages"][-1]["meta"]["choice"], CHOICE)
        self.assertIsNone(view["plan"])
        with self.assertRaisesRegex(StateError, "no plan"):
            chat.launch(self.store, pid)
        task = chat.send(self.store, pid, "Both")["task"]
        self.assertIn("A: A chosen class | B: Your equipment", self.store.task_instructions(task))

    def test_invalid_alternatives_never_launch_or_remove_compatibility_checks(self):
        for problem in ({"a": []}, {"a": CHOICE["b"]}, {"both": "yes"}, {"question": "a" * 241}, {"kind": "launch"}):
            with self.assertRaises(InputError):
                creative.read_choice(self.store, "s_mod", {"choice": CHOICE | problem})
