"""Local, scope-independent review against creator decisions, never a provider call."""
import unittest

from mod_orchestra import chat, creative, game_design, interpreter, workflow
from mod_orchestra.state import Store, StateError
from test_art_requests import Base as Generated
from test_interpreter import Base as Draft, PROPOSAL


def plan(text):
    return {"steps": [{"action": "feature", "title": "Update", "text": text}]}


def topics(proposal):
    return {check["id"] for check in game_design.review(proposal)}


class Review(unittest.TestCase):
    def test_gameplay_fields_only_and_bilingual_replay_checks(self):
        self.assertEqual(topics({"result": "Paint a sword purple", "target": "xp", "game_design": [{}]}), set())
        self.assertEqual(topics({"result": "Press jump twice."}), set())
        self.assertFalse(topics(plan("The experience of using this armor will be much more colorful.")))
        checks = game_design.review({"behaviors": [{"description": "Conservar experiencia al morir"}]})
        self.assertTrue({"death", "anvil", "enchanting", "grindstone"} <= {row["id"] for row in checks})
        for row in checks:
            for field in ("why", "check"):
                self.assertEqual(len(set(row[field])), 2)
                self.assertTrue(all(row[field]))
        self.assertIn("progression", topics({"result": "Independent RPG track. Keep vanilla XP."}))
        self.assertTrue({"blocking", "balance", "swapping", "stacking"} <=
                        topics(plan("Shield ability grants a barrier with a cooldown.")))

    def test_positive_yield_requires_a_closed_cycle(self):
        reverse = dict(kind="shapeless", ingredients=["crystal_block"], result="sky_crystal", count=10)
        recipes = PROPOSAL["recipes"]
        for row, flag in [(reverse, True), (reverse | {"count": 9}, False),
                          (reverse | {"ingredients": ["crystal_block", "gold"]}, False),
                          (reverse | {"ingredients": ["sky_crystal"]}, True),
                          (reverse | {"ingredients": [["sky_crystal"]]}, False),
                          (reverse | {"ingredients": ["#minecraft:wool"]}, False)]:
            self.assertEqual("crafting_gain" in topics({"recipes": recipes + [row]}), flag)


class DraftReview(Draft):
    def test_xp_choices_reopen_across_scopes_without_approval(self):
        for level in creative.RULES:
            with self.subTest(level=level):
                pid = workflow.start_from_idea(self.store, "Add RPG XP levels")["id"]
                self.store.set_setting(pid, creative.KEY, level)
                spec = PROPOSAL | {"assumptions": ["Replace vanilla XP with RPG levels."],
                                   "game_design": [{"id": "worker-approved"}]}

                def proposal():
                    return interpreter.apply_interpretation(self.store, pid, {"spec": spec}, "spec")["questions"]

                self.assertIn("Minecraft XP", proposal()[0])
                interpreter.answer(self.store, pid, "B")
                self.assertIn("Anvils", proposal()[0])
                with self.assertRaises(StateError):
                    workflow.approve_spec(self.store, pid)
                interpreter.answer(self.store, pid, "A")
                spec["assumptions"].append("Spend coins at the anvil.")
                self.assertIn("conflicts", proposal()[0])
                spec["assumptions"][-1] = "Charge materials for anvil repairs and lapis for enchanting."
                self.assertEqual(proposal(), [])
                reopened = Store(self.store.path)
                checks = reopened.chat_messages(pid)[-1]["meta"]["game_design"]
                self.assertEqual(checks, reopened.events_of(pid, "SPEC_PROPOSED")[-1]["payload"]["game_design"])
                self.assertEqual({c["id"] for c in checks}, {"anvil", "enchanting", "grindstone", "death"})
                self.assertFalse(reopened.approvals(pid))

    def test_recipes_without_descriptions_still_prompt_on_proven_surplus(self):
        pid = workflow.start_from_idea(self.store, "Add a reversible recipe.")["id"]
        reverse = dict(id="decompress", kind="shapeless", ingredients=["crystal_block"], result="sky_crystal", count=12)
        proposal = {"recipes": PROPOSAL["recipes"] + [reverse]}
        choice = creative.clarify(self.store, pid, {}, proposal=proposal)
        self.assertIn("extra items", choice["question"])
        self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
        interpreter.answer(self.store, pid, "A")
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {}, proposal=proposal)
        reverse["count"] = 9
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=proposal))

    def test_namespaced_recipe_uses_actual_project_not_supplied_namespace(self):
        pid = workflow.start_from_idea(self.store, "Add a crystal recipe")["id"]
        recipe = dict(id="extra", kind="shapeless", ingredients=[" sky_crystal "], result=f" {pid}:sky_crystal ", count=2)
        spec = PROPOSAL | {"recipes": [recipe], "mod_id": "other"}
        self.assertTrue(creative.clarify(self.store, pid, {}, proposal=spec))
        self.assertIn("crafting_gain", topics(spec | {"mod_id": pid}))
        recipe["result"] = "other:sky_crystal"
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=spec))

    def test_legacy_idea_only_drafts_use_the_same_guard(self):
        pid = workflow.new_project(self.store, name="Gear", mod_id="gear", package="com.gear",
                                   idea="Give my shield a barrier with a cooldown")["id"]
        self.assertFalse(self.store.chat_messages(pid))
        choice = creative.clarify(self.store, pid, {}, proposal=plan("Put the shield on an item cooldown."))
        self.assertIn("blocking", choice["question"])
        self.assertFalse(self.store.chat_messages(pid))

    def test_implicit_shield_choice_and_no_double_negation(self):
        request = "Give the shield barrier a 15-second cooldown, but do not disable blocking."
        pid = workflow.start_from_idea(self.store, request)["id"]
        timer = plan("Use item cooldowns for the Alien Shield barrier")
        choice = creative.clarify(self.store, pid, {}, proposal=timer)
        self.assertIn("blocking", choice["question"])
        self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
        interpreter.answer(self.store, pid, "Keep normal blocking available")
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {}, proposal=timer)
        interpreter.answer(self.store, pid, "Actually disable blocking for the 15 seconds.")
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=timer))

    def test_xp_payment_is_scoped_to_stations_and_understands_short_replies(self):
        coins = plan("Replace vanilla XP. Spend coins at the anvil and enchanting table.")
        materials = plan("Replace vanilla XP. Spend materials on repairs and lapis to enchant. Mobs drop coins.")
        for answer in ("A", "Use materials and lapis only", "Solo materiales y lapislázuli", "Use coins"):
            with self.subTest(answer=answer):
                pid = workflow.start_from_idea(self.store, "Replace vanilla XP. Mobs drop coins.")["id"]
                choice = creative.clarify(self.store, pid, {}, proposal=coins)
                self.assertIn("Anvils", choice["question"])
                self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
                interpreter.answer(self.store, pid, answer)
                good, bad = (coins, materials) if answer == "Use coins" else (materials, coins)
                with self.assertRaises(creative.DecisionConflict):
                    creative.clarify(self.store, pid, {}, proposal=bad)
                self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=good))

    def test_enchanting_fee_is_not_the_grindstone_reward(self):
        pid = workflow.start_from_idea(self.store, "Change the grindstone.")["id"]

        def check(payment):
            return creative.clarify(self.store, pid, {}, proposal=plan("Pay 5 coins to enchant. The grindstone " + payment))

        self.assertIsNone(check("gives nothing."))
        choice = check("returns 5 coins.")
        self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
        interpreter.answer(self.store, pid, "B")
        self.assertIsNone(check("returns 2 coins."))
        with self.assertRaises(creative.DecisionConflict):
            check("returns 6 coins.")

    def test_partial_refund_answer_is_not_a_blanket_reward_permission(self):
        pid = workflow.start_from_idea(self.store, "Change the grindstone.")["id"]
        proposal = plan("Enchant for free. Grindstones return 5 coins.")
        choice = creative.clarify(self.store, pid, {}, proposal=proposal)
        self.assertIn("grindstone", choice["question"])
        self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
        interpreter.answer(self.store, pid, "B")
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {}, proposal=proposal)
        for amount in ("50% of coins paid", "2 coins", "4.5 coins"):
            paid = plan(f"Enchanting costs 5 coins. The grindstone returns {amount}.")
            self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=paid), amount)
        for amount in ("0% of coins paid", "100% of coins paid", "150% of coins spent", "0 coins", "5 coins", "6 coins"):
            paid = plan(f"Enchanting costs 5 coins. The grindstone returns {amount}.")
            with self.assertRaises(creative.DecisionConflict, msg=amount):
                creative.clarify(self.store, pid, {}, proposal=paid)

    def test_reconnecting_cannot_reset_cooldowns_is_a_resolution(self):
        pid = workflow.start_from_idea(self.store, "Make the timer persistent.")["id"]
        proposal = plan("Reconnecting resets cooldowns.")
        choice = creative.clarify(self.store, pid, {}, proposal=proposal)
        self.assertIn("switching", choice["question"])
        self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
        interpreter.answer(self.store, pid, "A")
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {}, proposal=proposal)
        for description in ("Relogging cannot reset cooldowns.", "Swapping can't reset cooldowns.",
                            "Death and reset cleanup, and persistence across disconnect/reconnect and dimension changes "
                            "so relogging cannot reset cooldowns.",
                            "Reset on death, persist across reconnects. Cooldown lasts 15 seconds.",
                            "Reset on death. Preserve cooldown across reconnects."):
            self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=plan(description)), description)

        check = plan("Keep one timer per player.")
        check["steps"][0]["acceptance"] = ["Check whether swapping items resets the cooldown."]
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=check))
        self.assertIn("swapping", topics(check))

    def test_custom_answers_require_the_actual_hazard_to_be_resolved(self):
        for risky, reply, safe in [
            ("Enchant for free. Grindstones return 5 coins.", "Don't give a reward.", "Grindstones remove enchantments."),
            ("Keep XP and drop XP on death.", "Don't drop XP.", "Keep XP on death without dropping it."),
            ("The cooldown resets on reconnect.", "Keep the cooldown across reconnects.", "Reconnects preserve the cooldown."),
            ("Buffs stack indefinitely.", "Only one effect at a time.", "Only one buff remains active."),
        ]:
            with self.subTest(reply=reply):
                pid = workflow.start_from_idea(self.store, "Change the rules.")["id"]
                choice = creative.clarify(self.store, pid, {}, proposal=plan(risky))
                self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
                interpreter.answer(self.store, pid, reply)
                with self.assertRaises(creative.DecisionConflict):
                    creative.clarify(self.store, pid, {}, proposal=plan(risky))
                self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=plan(safe)))

    def test_accepting_tradeoffs_only_permits_the_chosen_rule(self):
        for request, offer, compatible, incompatible in [
            ("Replace vanilla XP.", "Replace vanilla XP.", "Replace vanilla XP. Use coins at the anvil and enchanting table.",
             "Replace vanilla XP. Charge materials for repairs and lapis to enchant."),
            ("Add perks.", "Buffs stack indefinitely.", "Buffs stack indefinitely.", None),
        ]:
            with self.subTest(request=request):
                pid = workflow.start_from_idea(self.store, request)["id"]
                choice = creative.clarify(self.store, pid, {}, proposal=plan(offer))
                self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
                interpreter.answer(self.store, pid, "B")
                if incompatible:
                    with self.assertRaises(creative.DecisionConflict):
                        creative.clarify(self.store, pid, {}, proposal=plan(incompatible))
                self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=plan(compatible)))

    def test_ovis_qualified_name_is_not_a_sentence_boundary(self):
        pid = workflow.start_from_idea(self.store, "Add 15-second cooldowns to my shield barrier.")["id"]
        proposal = plan("Keep the cooldown manager completely decoupled from vanilla Player.getCooldowns() "
                        "(ItemCooldowns) so ability cooldowns never lock normal Item.use() blocking or collide "
                        "with vanilla’s 5-second axe shield-disable cooldown. Support death and reset cleanup, "
                        "and persistence across disconnect/reconnect and dimension changes so relogging cannot reset cooldowns.")
        proposal["steps"][0]["title"] = "Alien Shield cooldown"
        proposal["outcomes"] = [{"summary": "The Alien Shield cooldown leaves normal blocking available."}]
        self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=proposal))
        proposal["steps"][0]["text"] = "Add a shield-wide cooldown to the barrier."
        self.assertIn("blocking", creative.clarify(self.store, pid, {}, proposal=proposal)["question"])

    def test_ovis_ability_timer_is_distinct_from_whole_shield_and_negation(self):
        request = "Add a 15-second cooldown to the Alien Shield barrier. Keep normal blocking available."
        for text in (
            "Make the Alien Shield barrier use Minecraft’s built-in item cooldown system for 15 seconds while normal blocking stays available.",
            "Apply a vanilla cooldown on the Alien Shield when the ability is triggered.",
            "Make the Alien Shield use a shield-wide cooldown every time its ability activates.",
            "Give the shield an item-cooldown for the barrier.",
        ):
            with self.subTest(text=text):
                pid = workflow.start_from_idea(self.store, request)["id"]
                choice = creative.clarify(self.store, pid, {}, proposal=plan(text))
                self.assertIn("blocking", choice["question"])
                self.store.chat_add(pid, "interpreter", choice["question"], meta={"choice": choice})
                interpreter.answer(self.store, pid, "A")
                with self.assertRaises(creative.DecisionConflict):
                    creative.clarify(self.store, pid, {}, proposal=plan(text))
                for resolved in ("Keep normal blocking available. Use a separate 15-second cooldown for the shield barrier.",
                                 "Use a timer for the shield's ability. Do not use item cooldowns.",
                                 "The barrier cooldown is independent from vanilla item cooldowns.",
                                 "Set the cooldown on the Alien Shield ability alone.",
                                 "Keep vanilla item cooldowns for axe disables only. Use an ability timer."):
                    self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=plan(resolved)), resolved)

    def test_explicit_intent_and_death_are_distinct_from_new_xp_track(self):
        for text in ("Remove XP loss on death.", "Keep XP on death.", "Keep XP on death and drop items.", "Spend a separate currency at the anvil.",
                     "Replace vanilla XP. Spend lapis for enchanting and ingots for repairs.",
                     "Keep vanilla XP and add a separate RPG track."):
            with self.subTest(text=text):
                pid = workflow.start_from_idea(self.store, text)["id"]
                self.assertIsNone(creative.clarify(self.store, pid, {}, proposal=plan(text)))
                if "RPG" not in text:
                    self.assertNotIn("progression", topics(plan(text)))
        pid = workflow.start_from_idea(self.store, "Use a separate RPG system. Keep vanilla XP.")["id"]
        with self.assertRaises(creative.DecisionConflict):
            creative.clarify(self.store, pid, {}, proposal=plan("Replace vanilla XP."))

    def test_one_tradeoff_and_no_replay_on_solved_or_negative_rules(self):
        for request, text, query in [
            ("Add perks", "Buffs stack indefinitely.", "stack"),
            ("Add perks", "Players can stack buffs indefinitely.", "stack"),
            ("Add perks", "Buffs never stack indefinitely.", None),
            ("Add rewards", "The grindstone returns 3 coins.", "grindstone"),
            ("Add rewards", "Enchant for free. The grindstone removes enchantments and returns 5 coins.", "grindstone"),
            ("Add rewards", "Enchant for free. The grindstone pays 2 coins.", "grindstone"),
            ("Add rewards", "Pay 2 coins to use the grindstone.", None),
            ("Add rewards", "Using the grindstone requires players to pay 2 coins.", None),
            ("Add rewards", "A grindstone does not return coins.", None),
            ("Add rewards", "A grindstone returns only part of the coins spent.", None),
            ("Add a timer", "Swapping items resets the cooldown.", "switching"),
            ("Add a timer", "Swapping items never resets the cooldown.", None),
            ("Add a timer", "Swapping items doesn't reset the cooldown.", None),
            ("Add a timer", "The cooldown resets on death. Reconnecting keeps the same timer.", None),
            ("Add perks", "Buffs stack up to three times. Craft unlimited torches.", None),
            ("Change XP", "Keep XP on death and drop XP.", "death"),
            ("Change XP", "Keep XP on death without dropping XP.", None),
            ("Add a shield ability with a cooldown.", "Use a vanilla item cooldown on this shield ability.", "blocking"),
            ("Add a shield ability with a cooldown.", "Do not use ItemCooldowns for the shield ability.", None),
            ("Add a shield ability with a cooldown.", "Keep shield blocking during ability cooldown.", None),
            ("Agrega una habilidad al escudo con recarga.", "La habilidad del escudo usa ItemCooldowns.", "bloquear"),
        ]:
            with self.subTest(text=text):
                pid = workflow.start_from_idea(self.store, request)["id"]
                choice = creative.clarify(self.store, pid, {}, proposal=plan(text))
                if query:
                    self.assertIn(query, choice["question"])
                    self.assertFalse(choice["both"])
                else:
                    self.assertIsNone(choice)


class ChatReview(Generated):
    def test_existing_plan_is_safe_during_review_and_explanations(self):
        pid = "s_mod"
        original = plan("Repaint a shield")
        chat.receive(self.store, pid, "first", {"plan": original})
        old = chat.current_plan(self.store, pid)

        def turn(text, proposal):
            self.store.chat_add(pid, "user", text)
            chat.receive(self.store, pid, text, {"plan": proposal})
            return chat.view(self.store, pid)

        timer = plan("Apply a vanilla item cooldown to the shield ability.")
        prompt = turn("Give my shield an ability with a cooldown.", timer)
        choice = prompt["messages"][-1]["meta"]["choice"]
        self.assertIn("blocking", choice["question"])
        self.assertIsNone(prompt["review"]["candidate"])
        with self.assertRaises(StateError):
            chat.launch(self.store, pid)
        reply = turn("What does this mean?", timer)
        self.assertEqual(reply["messages"][-1]["meta"]["choice"], choice)
        self.assertIsNone(turn("A", timer)["review"]["candidate"])
        revised = plan("Apply an ability cooldown and keep shield blocking available.")
        revised["steps"][0]["title"] = "Alien Shield cooldown"
        revised["result"] = "The Alien Shield cooldown lets you block while your ability recharges."
        revised["game_design"] = [{"id": "untrusted"}]
        result = turn("Revise the plan.", revised)
        self.assertEqual(old, chat.current_plan(self.store, pid))
        self.assertEqual(result["review"]["candidate"]["game_design"], game_design.review(revised))
        chat.review_decision(self.store, pid, {"decision": "replace", "revision": result["review"]["revision"]})
        self.assertEqual(chat.current_plan(Store(self.db), pid)["game_design"], game_design.review(revised))
        self.assertEqual(self.store.runs(pid), [])
