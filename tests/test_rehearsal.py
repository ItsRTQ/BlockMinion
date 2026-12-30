"""Disk checks use controlled player data and inert runners, never a game or a real save."""
import gzip
import json
import os
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import build, game_assets, nbt, rehearsal, save_check, smoke, update_drafts, workflow
from mod_orchestra.state import StateError, Store
from release_fixture import fake_jdk, seed_game_files, synthetic_build


def player(name, level=7, *, embedded=False, count=2, recipes=None, time=1, xp_seed=0):
    # NBT writer only emits byte arrays. Encode this UUID as the int array used by Java.
    record = {"DataVersion": 3955, "UUID": uuid.UUID(name).bytes,
              "Inventory": [{"id": "pearl:gem", "count": count}], "XpLevel": level,
              "abilities": {"flying": False}, "pearl:skill": "off"}
    if recipes is not None:
        record.update(recipeBook={"recipes": recipes, "toBeDisplayed": recipes}, XpSeed=xp_seed)
    raw = gzip.decompress(nbt.dumps({"Data": {"DataVersion": 3955, "Player": record, "Time": time}}
                                     if embedded else record))
    return gzip.compress(raw.replace(b"\x07\0\x04UUID\0\0\0\x10", b"\x0b\0\x04UUID\0\0\0\x04"), mtime=0)


class Rehearsal(unittest.TestCase):
    pid = "pearl"

    def setUp(self):
        self.enterContext(fake_jdk())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "test.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        p = workflow.new_project(self.store, name="Pearl", mod_id=self.pid, package="local.pearl", idea="items: gem")
        self.root = Path(p["root"])
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        synthetic_build(self.store, self.pid, warm=True)
        self.release = build.release_state(self.store, self.pid)
        self.players = [str(uuid.uuid4()) for _ in range(2)]

    def run_game(self, version, *, server=False, edit=None, save=True):
        request = smoke.request_smoke if server else smoke.request_client
        approval = request(self.store, self.pid)
        self.store.decide_approval(approval["id"], True, eula=True)
        replay = version != "1.0.0"
        self.assertEqual("verified update test copy" in approval["description"], replay)

        def runner(cmd, *, log, **kwargs):
            self.launch_uuid = kwargs["env"].get("BLOCKMINION_TEST_UUID")
            if server:
                self.assertIsNone(self.launch_uuid)
            else:
                self.assertIsNotNone(self.launch_uuid)
                guard = (log.parent / "launch.gradle").read_text()
                self.assertIn('run.args("--username", "BlockMinion", "--uuid", player)', guard)
                self.assertIn("Conflicting test player identity", guard)
            log.write_text("Loading 2 mods\n - pearl " + version + "\n[Render thread/INFO] Sound engine started\n")
            folder = log.parent / ("world" if server else "saves/Rehearsal" if replay else "saves/First")
            if replay:
                self.assertFalse((log.parent / "config").exists())
                self.assertFalse((folder / "session.lock").exists())
                self.assertTrue((folder / "level.dat").is_file())
                if save:
                    level = folder / "level.dat"
                    value = 2 if level.read_bytes() == nbt.dumps({"Data": {"DataVersion": 3955, "Time": 1}}) else 1
                    level.write_bytes(nbt.dumps({"Data": {"DataVersion": 3955, "Time": value}}))
                if edit:
                    edit(folder)
            else:
                self.world = folder
                (folder / "playerdata").mkdir(parents=True)
                (log.parent / "config").mkdir()
                (log.parent / "config/game.json").write_text("{}")
                (folder / "session.lock").write_bytes(b"no")
                (folder / "level.dat").write_bytes(nbt.dumps({"Data": {"DataVersion": 3955}}))
                for name in self.players:
                    (folder / "playerdata" / (name + ".dat")).write_bytes(player(name))
            return {"ready": True, "exit_code": 0, "duration_s": 1}

        with patch.object(smoke, "run_watch" if server else "run_logged", side_effect=runner):
            execute = smoke.server_smoke if server else smoke.run_client
            result = execute(self.store, self.pid, approval["id"])
        self.assertEqual(result["status"], "SERVER_BOOT_PASS" if server else "CLIENT_CLOSED")
        return approval["id"]

    def start(self):
        draft = update_drafts.start(self.store, self.pid, confirmed=True, version=self.release["version"],
                                    revision=self.release["revision"])
        self.draft = Path(self.store.project(self.pid)["root"])
        self.assertIn(self.view()["reason"], ("NEEDS_BUILD", "NO_SAVE"))
        synthetic_build(self.store, self.pid)
        self.addCleanup(workflow.rmtree_long, self.draft)
        seed_game_files(game_assets._cache_root(self.draft))
        return draft

    def view(self):
        release = build.release_state(self.store, self.pid)
        return update_drafts.view(self.store, self.pid, release)["rehearsal"]

    def action(self, action="check", **kwargs):
        args = {"revision": self.view()["revision"], "confirmed": True, "action": action}
        return rehearsal.rehearse(self.store, self.pid, **(args | kwargs))

    def test_backup_restore_and_reopen_never_verify_multiplayer(self):
        self.run_game("1.0.0")
        self.start()
        self.assertEqual(self.view()["kind"], "client")
        old = self.view()["revision"]
        with self.assertRaises(StateError):
            self.action(confirmed=False)
        report = self.action()
        self.assertTrue(report["restored"])
        self.assertIsNone(report["save_observed"])
        self.assertEqual(report["players"], 2)
        with self.assertRaises(StateError):
            self.action("prepare", revision=old)
        self.action("prepare")
        self.store = Store(self.store.path)
        grant = self.run_game("1.0.1")
        self.assertEqual(build.release_state(self.store, self.pid)["client"]["phase"], "idle")
        self.assertTrue(self.view()["report"]["progress_unchanged"])
        self.assertFalse(self.view()["prepared"])
        with self.assertRaises(StateError):
            smoke.run_client(self.store, self.pid, grant)
        self.action("prepare")
        name = self.players[0]
        self.run_game("1.0.1", edit=lambda w: (w / "playerdata" / (name + ".dat")).write_bytes(player(name, 9)))
        self.assertFalse(self.view()["report"]["progress_unchanged"])
        self.assertFalse(self.view()["report"]["player_files_unchanged"])
        self.assertEqual(self.view()["report"]["replays"], 2)
        self.assertTrue(self.view()["report"]["save_observed"])
        self.assertFalse(workflow.summary(self.store, self.pid)["compatibility"]["compatible"])
        self.assertNotIn(name, json.dumps(self.store.events_of(self.pid, rehearsal._EVENT)))
        self.assertEqual((self.world / "playerdata" / (name + ".dat")).read_bytes(), player(name))

    def test_legacy_check_restarts_from_original_host_without_exporting_identity(self):
        self.run_game("1.0.0")
        host = self.players[0]
        self.assertEqual(self.launch_uuid, save_check.client_identity(None))
        (self.world / "level.dat").write_bytes(player(host, embedded=True))
        self.start()
        self.action()
        self.action("prepare")
        old = self.store.events_of(self.pid, rehearsal._EVENT)[-1]["payload"]
        old.pop("comparison")
        self.store.add_event(self.pid, "controller", rehearsal._EVENT, old)
        self.assertNotIn("report", self.view())
        self.assertFalse(self.view()["prepared"])
        self.action()
        self.action("prepare")
        self.run_game("1.0.1", edit=lambda w: (w / "level.dat").write_bytes(
            player(host, embedded=True, time=2)))
        self.assertEqual(self.launch_uuid, host)
        report = self.view()["report"]
        self.assertTrue(report["progress_unchanged"])
        self.assertFalse(report["identity_changed"])
        self.assertNotIn(host, json.dumps(self.store.events_of(self.pid, "LAUNCH_ATTEMPT")))
        self.assertNotIn(host, json.dumps(self.store.events_of(self.pid, rehearsal._EVENT)))
        self.assertNotIn(host, json.dumps(self.store.approvals(self.pid)))
        self.action("prepare")
        self.run_game("1.0.1", edit=lambda w: (w / "level.dat").write_bytes(
            player(self.players[1], embedded=True, time=3)))
        self.assertTrue(self.view()["report"]["identity_changed"])
        self.assertFalse(self.view()["report"]["progress_unchanged"])
        self.action("prepare")
        self.run_game("1.0.1", edit=lambda w: (w / "level.dat").write_bytes(
            player(host, embedded=True, time=4)))
        self.assertEqual(self.launch_uuid, host)
        self.assertTrue(self.view()["report"]["progress_unchanged"])

    def test_only_new_mod_recipes_and_corresponding_advancements_are_expected(self):
        name = self.players[0]
        before, after = self.root / "before", self.root / "after"
        old_jar, new_jar = self.root / "old.jar", self.root / "new.jar"
        with zipfile.ZipFile(old_jar, "w") as jar:
            jar.writestr("data/pearl/recipe/old.json", '{"type":"minecraft:crafting_shaped"}')
        with zipfile.ZipFile(new_jar, "w") as jar:
            for item in ("old", "dagger"):
                jar.writestr(f"data/pearl/recipe/{item}.json", '{"type":"minecraft:crafting_shaped"}')
            jar.writestr("data/pearl/advancement/recipes/dagger.json",
                         '{"rewards":{"recipes":["pearl:dagger"]},"criteria":{"has_input":{}}}')
        for path in (before, after):
            (path / "advancements").mkdir(parents=True)
            (path / "playerdata").mkdir()
        original = {"DataVersion": 3955, "pearl:milestone": {"done": True}}
        gained = {"criteria": {"has_input": "2026-12-29 04:27:08 -0400"}, "done": True}
        advanced = original | {"pearl:recipes/dagger": gained}

        def write(path, recipes, advancements, **changes):
            (path / "level.dat").write_bytes(player(name, embedded=True, recipes=recipes, **changes))
            (path / f"playerdata/{name}.dat").write_bytes(player(name, recipes=recipes, **changes))
            (path / f"advancements/{name}.json").write_text(json.dumps(advancements))

        def compare():
            return save_check.compare(before, rehearsal._world_files(before), after, rehearsal._world_files(after),
                                      old_jar, new_jar, "pearl")

        write(before, ["pearl:gem"], original)
        expected = ["pearl:dagger", "pearl:gem"]
        write(after, expected, advanced, xp_seed=3)
        self.assertEqual(compare(), (True, False, 1))
        for recipes, advances, changes in [
            (expected, advanced, {"level": 6}), (expected, advanced, {"count": 1}),
            (["pearl:dagger"], advanced, {}),
            (["pearl:gem", "pearl:old"], original, {}), (expected + ["other:new"], advanced, {}),
            (expected, {"pearl:recipes/dagger": gained}, {}),
            (expected, advanced | {"pearl:milestone": {"done": False}}, {}),
            (expected, advanced | {"pearl:recipes/unrelated": gained}, {}),
            (["pearl:gem"], advanced, {}),
        ]:
            with self.subTest(recipes=recipes, advancements=advances, changes=changes):
                write(after, recipes, advances, **changes)
                self.assertEqual(compare(), (False, False, 0))
        (after / f"playerdata/{name}.dat").unlink()
        self.assertEqual(compare(), (False, True, 0))

    def test_client_world_has_priority_over_later_server_smoke(self):
        self.run_game("1.0.0")
        self.run_game("1.0.0", server=True)
        self.start()
        self.assertEqual(self.view()["kind"], "client")
        self.assertTrue(self.action()["restored"])

    def test_no_save_after_expected_recipe_does_not_report_progress_loss(self):
        self.run_game("1.0.0")
        name = self.players[0]
        path = Path("playerdata") / (name + ".dat")
        (self.world / path).write_bytes(player(name, recipes=["pearl:gem"]))
        self.start()
        self.action()
        recipes = ["pearl:gem", "pearl:dagger"]
        # The synthetic JAR has no resources. Only stub its verified recipe delta.
        with patch.object(save_check, "_additions", return_value=({b"pearl:dagger": "pearl:dagger"}, {})):
            self.action("prepare")
            self.run_game("1.0.1", edit=lambda w: (w / path).write_bytes(player(name, recipes=recipes)))
            self.assertEqual(self.view()["report"]["recipe_unlocks"], 1)
            self.action("prepare")
            self.run_game("1.0.1", save=False)
            report = self.view()["report"]
            self.assertFalse(report["save_observed"])
            self.assertIsNone(report["progress_unchanged"])
            self.assertEqual(report["recipe_unlocks"], 0)
            self.action("prepare")
            self.run_game("1.0.1", save=False, edit=lambda w: (w / path).write_bytes(
                player(name, recipes=recipes, count=1)))
            self.assertFalse(self.view()["report"]["progress_unchanged"])

    def test_no_world_save_does_not_prove_progress_or_replace_previous_copy(self):
        self.run_game("1.0.0")
        self.start()
        self.action()
        self.action("prepare")
        self.run_game("1.0.1")
        self.assertTrue(self.view()["report"]["save_observed"])
        source = self.store.events_of(self.pid, rehearsal._EVENT)[-1]["payload"]["next"]
        self.action("prepare")
        self.run_game("1.0.1", save=False)
        state = self.view()
        self.assertFalse(state["report"]["save_observed"])
        self.assertIsNone(state["report"]["progress_unchanged"])
        self.assertIsNone(state["report"]["player_files_unchanged"])
        self.assertTrue(state["can_prepare"])
        self.assertEqual(self.store.events_of(self.pid, rehearsal._EVENT)[-1]["payload"]["next"], source)

    def test_prepared_server_replay_still_offers_approval_after_a_successful_run(self):
        from mod_orchestra import guidance

        def actions():
            data = workflow.summary(self.store, self.pid)
            guide = guidance.guidance(self.store, self.pid, release=data["release"], approvals=data["approvals"])
            self.assertIn("SERVER_BOOT_PASS", guide["levels"])
            return {s["action"]: s["payload"] for s in guide["steps"]}

        self.run_game("1.0.0", server=True)
        self.start()
        self.action()
        self.action("prepare")
        first = self.run_game("1.0.1", server=True)
        self.assertNotIn("request-smoke", actions())
        self.action("prepare")
        self.assertIn("request-smoke", actions())
        with patch.object(guidance, "levels_for_current_source",
                          return_value={"BUILD_PASS", "SERVER_BOOT_PASS", "CLIENT_BOOT_PASS", "CONTENT_VERIFIED"}):
            self.assertIn("request-smoke", actions())
        second = smoke.request_smoke(self.store, self.pid)["id"]
        self.assertNotEqual(first, second)
        self.assertEqual(actions()["decide"], {"approval_id": second, "grant": True})
        with self.assertRaisesRegex(StateError, "EULA"):
            self.store.decide_approval(second, True)
        self.store.decide_approval(second, True, eula=True)
        self.assertEqual(actions()["server-smoke"], {"approval_id": second})
        self.action("cancel")
        self.assertNotIn("server-smoke", actions())
        self.assertNotIn("request-smoke", actions())

    def test_server_replay_requires_fresh_eula_and_cannot_reuse_prior_approval(self):
        self.run_game("1.0.0", server=True)
        self.start()
        self.assertEqual(self.view()["kind"], "server")
        self.action()
        self.action("prepare")
        stale = smoke.request_smoke(self.store, self.pid)["id"]
        self.store.decide_approval(stale, True, eula=True)
        self.action("cancel")
        with self.assertRaises(StateError):
            smoke.server_smoke(self.store, self.pid, stale)
        self.action("prepare")
        self.run_game("1.0.1", server=True)
        self.assertTrue(self.view()["report"]["progress_unchanged"])
        self.assertTrue((self.world / "level.dat").exists())

    def test_filesystem_world_without_controller_run_is_ignored(self):
        (self.root / "run/saves/real").mkdir(parents=True)
        self.start()
        self.assertEqual(self.view()["reason"], "NO_SAVE")
        with self.assertRaises(StateError):
            rehearsal.rehearse(self.store, self.pid, revision=None, confirmed=True)

    def test_unknown_schema_denied_and_data_packs_never_seeded(self):
        self.run_game("1.0.0")
        self.start()
        (self.world / "level.dat").write_bytes(nbt.dumps({"Data": {"DataVersion": 8888}}))
        with self.assertRaises(StateError):
            self.action()
        self.assertEqual(self.view()["reason"], "UNSAFE")
        (self.world / "level.dat").write_bytes(nbt.dumps({"Data": {"DataVersion": 3955}}))
        (self.world / "datapacks").mkdir()
        (self.world / "datapacks/test.zip").write_bytes(b"not trusted")
        self.action()
        self.assertFalse(self.view()["can_prepare"])
        with self.assertRaises(StateError):
            self.action("prepare")

    def test_rebuild_reuses_only_verified_identical_backup_with_fresh_evidence(self):
        self.run_game("1.0.0")
        self.start()
        self.action()
        self.action("prepare")
        prior = self.store.events_of(self.pid, rehearsal._EVENT)[-1]["payload"]
        backup = self.draft / prior["folder"] / "backup"
        saved = (backup / "world/level.dat").stat()
        synthetic_build(self.store, self.pid)
        self.assertEqual(self.view()["reason"], "READY")
        self.action()
        current = self.store.events_of(self.pid, rehearsal._EVENT)[-1]["payload"]
        self.assertNotEqual(current["revision"], prior["revision"])
        self.assertEqual(current["folder"], prior["folder"])
        self.assertFalse(self.view()["prepared"])
        self.assertTrue(os.path.samestat(saved, (backup / "world/level.dat").stat()))
        self.assertEqual(list((self.draft / "run").iterdir()), [backup.parent])
        (self.world.parent.parent / "config/game.json").write_text('{"changed":true}')
        synthetic_build(self.store, self.pid)
        self.action()
        self.assertEqual(len(list(self.draft.glob("run/rehearsal-*/backup"))), 2)
        self.assertEqual((backup / "config/game.json").read_text(), "{}")

    def test_unpublished_backup_is_removed_on_late_failure_but_never_the_source_or_existing_backup(self):
        self.run_game("1.0.0")
        self.start()
        original = rehearsal._world_files(self.world)
        check = rehearsal._check

        def late(*args):
            check(*args)
            raise StateError("simulated stale release after copy")

        def short_write(src, dest):
            dest.write(src.read(3))
            raise OSError("disk full")

        with patch.object(rehearsal.shutil, "copyfileobj", side_effect=short_write), self.assertRaises(StateError):
            self.action()
        self.assertFalse(list((self.draft / "run").iterdir()))
        with patch.object(rehearsal, "_check", side_effect=late), self.assertRaises(StateError):
            self.action()
        self.assertFalse(list((self.draft / "run").iterdir()))
        with patch.object(rehearsal, "_record", side_effect=OSError("write failure")), self.assertRaises(OSError):
            self.action()
        self.assertFalse(list((self.draft / "run").iterdir()))
        self.action()
        folder, = self.draft.glob("run/rehearsal-*")
        previous = rehearsal._files(folder)
        synthetic_build(self.store, self.pid)
        with patch.object(rehearsal, "_record", side_effect=OSError("write failure")), self.assertRaises(OSError):
            self.action()
        self.assertEqual(list((self.draft / "run").iterdir()), [folder])
        self.assertEqual(previous, rehearsal._files(folder))
        self.assertEqual(original, rehearsal._world_files(self.world))

    def test_combined_backup_size_checked_before_copying(self):
        self.run_game("1.0.0")
        self.start()
        world_bytes = sum(p.stat().st_size for p in self.world.rglob("*") if p.is_file())
        with patch.object(rehearsal, "_LIMIT", world_bytes), patch.object(rehearsal, "_copy_file") as copy:
            self.assertTrue(rehearsal._world_files(self.world))
            with self.assertRaises(StateError):
                self.action()
        copy.assert_not_called()
        self.assertFalse(list(self.draft.glob("run/rehearsal-*")))
        self.assertFalse(list(self.draft.glob("run/restore-*")))

    def test_failed_rehearsal_never_sweeps_new_contents(self):
        self.run_game("1.0.0")
        self.start()

        def fail(store, pid, record):
            (self.draft / record["folder"] / "mine.txt").write_text("keep")
            raise OSError("could not record")

        with patch.object(rehearsal, "_record", side_effect=fail), self.assertRaises(OSError):
            self.action()
        folder, = self.draft.glob("run/rehearsal-*")
        self.assertEqual((folder / "mine.txt").read_text(), "keep")
        self.assertTrue((folder / "backup/world/level.dat").is_file())

    def test_modified_backup_is_not_used_and_rebuild_invalidates_check(self):
        self.run_game("1.0.0")
        self.start()
        self.action()
        self.action("prepare")
        grant = smoke.request_client(self.store, self.pid)["id"]
        self.store.decide_approval(grant, True)
        next(self.draft.glob("run/rehearsal-*/backup/world/level.dat")).write_bytes(b"edited")
        with patch.object(smoke, "run_logged") as runner, self.assertRaises(StateError):
            smoke.run_client(self.store, self.pid, grant)
        runner.assert_not_called()
        self.assertFalse(self.view()["prepared"])
        self.assertEqual(self.view()["reason"], "UNSAFE")
        self.assertTrue(self.action()["restored"])
        synthetic_build(self.store, self.pid)
        self.assertEqual(self.view()["reason"], "READY")

    def test_reject_links_and_non_matching_source(self):
        self.run_game("1.0.0")
        self.start()
        link = self.world / "extra"
        os.link(self.world / "level.dat", link)
        with self.assertRaises(StateError):
            self.action()
        link.unlink()
        (self.root / "build/libs/pearl-1.0.0.jar").write_bytes(b"wrong")
        with self.assertRaises(StateError):
            self.action()

    def test_missing_or_invalid_embedded_identity_is_not_an_empty_world(self):
        world = self.root / "world"
        world.mkdir()
        level = world / "level.dat"
        for data in (b"bad gzip", nbt.dumps({"Data": {"DataVersion": 3955, "Player": {}}}),
                     gzip.compress(b"\x0a\x00\x00\x0a\x00")):
            level.write_bytes(data)
            with self.assertRaises(StateError):
                rehearsal.progress(world, rehearsal._world_files(world))

    def test_embedded_and_offline_player_count_once_but_compare_separately(self):
        world = self.root / "world"
        (world / "playerdata").mkdir(parents=True)
        name = self.players[0]

        def snapshot(*, host_level=7, offline_count=2):
            (world / "level.dat").write_bytes(player(name, host_level, embedded=True))
            (world / "playerdata" / (name + ".dat")).write_bytes(player(name, count=offline_count))
            players, progress = rehearsal.progress(world, rehearsal._world_files(world))
            self.assertEqual(players, 1)
            return progress

        original = snapshot()
        self.assertNotEqual(original, snapshot(host_level=8))
        self.assertNotEqual(original, snapshot(offline_count=1))
        self.assertEqual(original, snapshot())

    def test_malformed_player_identity_and_changed_progress_are_detected(self):
        world = self.root / "world"
        (world / "playerdata").mkdir(parents=True)
        (world / "level.dat").write_bytes(nbt.dumps({"Data": {"DataVersion": 3955}}))
        name, other = self.players
        file = world / "playerdata" / (name + ".dat")
        file.write_bytes(player(other))
        with self.assertRaises(StateError):
            rehearsal.progress(world, rehearsal._world_files(world))
        file.write_bytes(player(name))
        before = rehearsal.progress(world, rehearsal._world_files(world))
        for marker, replacement in [(b"pearl:gem", b"pearl:key"), (b"off", b"yes")]:
            file.write_bytes(gzip.compress(gzip.decompress(player(name)).replace(marker, replacement)))
            self.assertNotEqual(before, rehearsal.progress(world, rehearsal._world_files(world)))
