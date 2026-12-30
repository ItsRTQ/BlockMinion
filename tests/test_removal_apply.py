"""Controller-side removal through real project state, without invoking any provider."""
import json
from unittest.mock import patch

from mod_orchestra import backups, build, chat, execution, fabric, made, modmap, removal, removal_apply as apply, update_drafts
from mod_orchestra.state import StateError, Store
from release_fixture import fake_jdk, synthetic_build
import test_item3d as models
from test_removal_inspect import seed_recipe


PID = "m_mod"


class RemovalApply(models.Base):
    IDEA = "items: moon gem; blocks: moon ore; tab: Moon"

    def review(self, card):
        plan = {"turn": "m_mod:CHAT:99", "steps": [{"action": "remove", "card": card}]}
        self.store.set_setting(PID, chat.PLAN_KEY, plan)
        preview = chat.removal_review(self.store, PID, plan)
        self.assertFalse(preview["blocker"])
        return {"turn": plan["turn"], "revision": preview["revision"]}

    def snapshot(self):
        return {p.relative_to(self.ws).as_posix(): p.read_bytes() for p in self.ws.rglob("*") if p.is_file()}

    def test_recreate_after_removal_preserves_history_and_invalidates_build(self):
        before = self.snapshot()
        original = seed_recipe(self.store, PID)
        self.store.update_project(PID, status="GAME_VERIFIED")
        self.store.set_global("provider", "claude-code")
        payload = self.review(original)
        removed = {"created": [], "modified": [], "removed": sorted(modmap.custom_cards(self.store, PID)[original]["files"])}
        self.assertEqual(apply.execute(self.store, PID, payload),
                         {"removed": "lunar_ink", "card": original, "operations": removed})
        self.store = Store(self.db)
        self.assertFalse(self.store.get_setting(PID, "execution_lock"))
        self.assertIsNone(chat.current_plan(self.store, PID))
        self.assertEqual(self.store.project(PID)["status"], "SOURCE_GENERATED_UNVERIFIED")
        self.assertNotIn("lunar_ink", made.entries(self.store, PID))
        self.assertNotIn(original, modmap.custom_cards(self.store, PID))
        self.assertNotIn("lunar_ink", str(made.view(self.store, PID)))
        self.assertNotIn("lunar_ink", str(modmap.mod_map(self.store, PID)["cards"]))
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")
        self.assertEqual(self.store.events_of(PID, "FEATURE_REMOVED")[-1]["payload"]["operations"], removed)
        after = self.snapshot()
        for snap in (before, after):
            del snap[apply._MANIFEST]
        self.assertEqual(before, after)
        with self.assertRaises(StateError):
            apply.execute(self.store, PID, payload)
        new = seed_recipe(self.store, PID, provider="claude-code")
        self.assertNotEqual(new, original)
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")
        self.store.set_global("provider", "antigravity-cli")
        apply.execute(self.store, PID, self.review(new))
        self.assertEqual(len(self.store.events_of(PID, "FEATURE_REMOVED")), 2)

    def test_shared_unlock_only_loses_our_reward(self):
        card = seed_recipe(self.store, PID, shared=True)
        outcome = apply.execute(self.store, PID, self.review(card))
        unlock = self.res / "data/m_mod/advancement/recipes/shared.json"
        self.assertEqual(outcome["operations"], {"created": [], "modified": [unlock.relative_to(self.ws).as_posix()],
                                                 "removed": ["src/main/resources/data/m_mod/recipe/lunar_ink.json"]})
        self.assertEqual(self.store.events_of(PID, "FEATURE_REMOVED")[-1]["payload"]["operations"], outcome["operations"])
        self.assertEqual(json.loads(unlock.read_text())["rewards"]["recipes"], ["minecraft:black_dye"])
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")

    def test_classify_accepted_files_only_without_changing_ordinary_manifest_format(self):
        new = "src/main/resources/data/m_mod/recipe/other.json"
        changed = "src/main/resources/assets/m_mod/lang/en_us.json"
        (self.ws / new).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / new).write_bytes(b"{}")
        (self.ws / changed).write_bytes(b"{}")
        result = fabric.accept_changes(self.ws, run_id="test", actor="agent:coder",
                                       changed=[changed, new, "missing.txt", "src/main/resources/fabric.mod.json"])
        self.assertEqual(result["operations"], {"created": [new], "modified": [changed], "removed": []})
        self.assertEqual(result["accepted"], sorted([new, changed]))
        self.assertEqual(result["unchanged_or_missing"], ["missing.txt"])
        manifest = json.loads((self.ws / apply._MANIFEST).read_text("utf8"))
        self.assertEqual(set(manifest["revisions"][-1]), {"files", "actor", "run", "at"})

    def test_manifest_rejects_untracked_duplicate_and_conflicting_removal_claims(self):
        manifest = {"files": {"recipe.json": "old"}}
        for deleted, files in [(("missing.json",), {}), (("recipe.json", "recipe.json"), {}),
                               (("recipe.json",), {"recipe.json": "new"})]:
            with self.subTest(deleted=deleted, files=files):
                with self.assertRaises(StateError):
                    fabric.revised_manifest(manifest, run_id="a", actor="controller", files=files, removed=deleted)
                with self.assertRaises(StateError):
                    fabric.current_hashes(manifest | {"revisions": [{"removed": list(deleted), "files": files}]})

    def test_stale_build_cannot_be_delivered_and_build_tasks_reopen(self):
        self.enterContext(fake_jdk())
        card = seed_recipe(self.store, PID)
        synthetic_build(self.store, PID)
        prior = build.release_state(self.store, PID)
        self.assertTrue(prior["test"]["enabled"])
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='DONE' WHERE id=?", (PID + ":GAME",))
        apply.execute(self.store, PID, self.review(card))
        release = build.release_state(self.store, PID)
        self.assertTrue(release["build"]["enabled"])
        self.assertFalse(release["test"]["enabled"])
        self.assertFalse(release["package"]["enabled"])
        with self.assertRaises(StateError):
            build.package_jar(self.store, PID, prior["version"], prior["revision"])
        tasks = {t["id"]: t["state"] for t in self.store.tasks(PID)}
        self.assertEqual(tasks[PID + ":BUILD"], "READY")
        self.assertEqual(tasks[PID + ":GAME"], "BACKLOG")
        synthetic_build(self.store, PID)
        self.assertTrue(build.release_state(self.store, PID)["test"]["enabled"])

    def test_discard_draft_restores_recipe_catalog_and_saved_build(self):
        self.enterContext(fake_jdk())
        self.enterContext(patch.object(backups, "BACKUPS", self.db.parent / "backups"))
        card = seed_recipe(self.store, PID)
        recipe = "src/main/resources/data/m_mod/recipe/lunar_ink.json"
        synthetic_build(self.store, PID)
        saved = build.release_state(self.store, PID)
        self.assertTrue(saved["package"]["enabled"])
        original = self.snapshot()
        self.assertIn(recipe, original)

        update_drafts.start(self.store, PID, confirmed=True, version=saved["version"], revision=saved["revision"])
        draft = update_drafts.workspace_root(self.store, PID)
        self.assertNotEqual(draft, self.ws)
        self.assertTrue((draft / recipe).is_file())
        apply.execute(self.store, PID, self.review(card))
        self.assertFalse((draft / recipe).exists())
        self.assertNotIn(card, modmap.custom_cards(self.store, PID))
        self.assertNotIn("lunar_ink", made.entries(self.store, PID))
        self.assertEqual(self.snapshot(), original)

        view = update_drafts.view(self.store, PID, {})
        update_drafts.discard(self.store, PID, key=view["key"], revision=view["revision"], confirmed=True)
        reopened = Store(self.db)
        self.assertEqual(update_drafts.workspace_root(reopened, PID), self.ws)
        self.assertEqual(self.snapshot(), original)
        self.assertIn(card, modmap.custom_cards(reopened, PID))
        self.assertIn("lunar_ink", made.entries(reopened, PID))
        restored = build.release_state(reopened, PID)
        self.assertEqual(restored["revision"], saved["revision"])
        self.assertTrue(restored["package"]["enabled"])
        self.assertTrue(restored["test"]["enabled"])

    def test_stale_approval_and_request_paths_rejected(self):
        payload = self.review(seed_recipe(self.store, PID))
        with self.assertRaises(StateError):
            apply.execute(self.store, PID, payload | {"delete": ["src/main/resources/fabric.mod.json"]})
        self.store.chat_add(PID, "user", "Wait")
        before = self.snapshot()
        with self.assertRaises(StateError):
            apply.execute(self.store, PID, payload)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(self.store.get_setting(PID, "execution_lock"))

    def test_database_failure_after_install_restores_source_and_catalog(self):
        card = seed_recipe(self.store, PID, shared=True)
        payload = self.review(card)
        before = self.snapshot()
        with patch.object(Store, "chat_add", side_effect=StateError("write failed")):
            with self.assertRaisesRegex(StateError, "write failed"):
                apply.execute(self.store, PID, payload)
        self.assertEqual(before, self.snapshot())
        self.assertIn(card, modmap.custom_cards(self.store, PID))
        self.assertIn("lunar_ink", made.entries(self.store, PID))
        self.assertEqual(self.store.events_of(PID, "FEATURE_REMOVED"), [])
        self.assertIsNone(self.store.get_setting(PID, "execution_lock"))

    def test_partial_write_restores_missing_files(self):
        payload = self.review(seed_recipe(self.store, PID))
        before = self.snapshot()
        write = apply._replace
        def fail(root, rel, expected, data, temp):
            if rel == apply._MANIFEST:
                raise OSError("Locked")
            write(root, rel, expected, data, temp)
        with patch.object(apply, "_replace", side_effect=fail), self.assertRaises(OSError):
            apply.execute(self.store, PID, payload)
        self.assertEqual(before, self.snapshot())
        self.assertIsNone(self.store.get_setting(PID, "execution_lock"))

    def test_failed_staging_flush_leaves_no_temp_and_restores_source(self):
        payload = self.review(seed_recipe(self.store, PID))
        before = self.snapshot()
        with patch.object(apply.os, "fsync", side_effect=[OSError("no space"), None, None]), self.assertRaises(OSError):
            apply.execute(self.store, PID, payload)
        self.assertEqual(before, self.snapshot())
        self.assertIsNone(self.store.get_setting(PID, "execution_lock"))

    def test_recovery_preserves_inconclusive_staging_without_blocking_rollback(self):
        card = seed_recipe(self.store, PID, shared=True)
        payload = self.review(card)
        impact = removal.inspect(self.store, PID, card)
        for contents in (b"", b'{"generator":', b"foreign content"):
            with self.subTest(contents=contents):
                before = self.snapshot()
                journal, changes = apply._prepare(self.ws, impact, payload["revision"])
                lock = execution.Execution(self.store, PID, "remove")
                lock.lock.update(owner=0, removal=journal)
                with self.store.tx() as con:
                    lock._save(con)
                # The controller died while staging the manifest after the recipe and unlock.
                for rel in impact["delete"]:
                    (self.ws / rel).unlink()
                for rel in impact["edits"]:
                    (self.ws / rel).write_bytes(changes[rel])
                (self.ws / journal["temp"]).write_bytes(contents)
                execution.reconcile_execution(Store(self.db), PID, confirmed_stopped=True)
                self.assertEqual(self.snapshot(), before | {journal["temp"]: contents})
                self.assertIsNone(self.store.get_setting(PID, "execution_lock"))
                self.assertEqual(self.store.events_of(PID, "REMOVAL_STAGING_RETAINED")[-1]["payload"],
                                 {"path": journal["temp"]})
                self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")

    def test_reconcile_interruption_requires_confirmation_and_keeps_foreign_edit(self):
        card = seed_recipe(self.store, PID)
        payload = self.review(card)
        before = self.snapshot()
        impact = removal.inspect(self.store, PID, card)
        journal, changes = apply._prepare(self.ws, impact, payload["revision"])
        lock = execution.Execution(self.store, PID, "remove")
        lock.lock.update(owner=0, removal=journal)
        with self.store.tx() as con:
            lock._save(con)
        target = self.ws / impact["delete"][0]
        target.unlink()
        (self.ws / journal["temp"]).write_bytes(changes[apply._MANIFEST])
        with self.assertRaises(StateError):
            execution.reconcile_execution(self.store, PID, confirmed_stopped=False)
        target.write_bytes(b"unrelated")
        with self.assertRaises(StateError):
            execution.reconcile_execution(self.store, PID, confirmed_stopped=True)
        self.assertEqual(target.read_bytes(), b"unrelated")
        self.assertTrue(self.store.get_setting(PID, "execution_lock"))
        target.unlink()
        execution.reconcile_execution(Store(self.db), PID, confirmed_stopped=True)
        self.assertEqual(before, self.snapshot())
        self.assertIsNone(self.store.get_setting(PID, "execution_lock"))
        self.assertNotIn("removal", self.store.events_of(PID, "EXECUTION_RECONCILED")[0]["payload"])
