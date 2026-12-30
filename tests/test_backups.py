"""Backups: a point a project can be brought back to, files and record together."""
import json
import zipfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import backups, build, chat
from mod_orchestra.execution import execution, reconcile_execution
from release_fixture import fake_jdk
from mod_orchestra.dispatch import dispatch
from mod_orchestra.modmap import request_change
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError

from test_art_requests import Base, handoff


class Backups(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(self.ws).parent / "backups-home"
        p = patch.object(backups, "BACKUPS", self.home); p.start(); self.addCleanup(p.stop)

    def snapshot(self):
        files = {p.relative_to(self.ws).as_posix(): p.read_bytes() for p in sorted(self.ws.rglob("*")) if p.is_file()}
        rows = backups._rows(self.store, "s_mod")
        for table in ("events",):   # a backup and a restore are themselves events; compare the rest of the record
            rows.pop(table)
        return files, json.dumps(rows, sort_keys=True, default=str)

    def test_a_restore_brings_back_the_files_and_the_record(self):
        (self.ws / "src/main/java").mkdir(parents=True, exist_ok=True)
        code = self.ws / "src/main/java/Thing.java"; code.write_text("class Thing { int damage = 2; }", encoding="utf8")
        chat.send(self.store, "s_mod", "before the risky change")
        files, record = self.snapshot()
        made = backups.create(self.store, "s_mod", "  before   the big change ")
        self.assertEqual(made["note"], "before the big change"); self.assertFalse(made["automatic"]); self.assertGreaterEqual(made["files"], 1)
        # the risky change: a file edited, one added, one removed, a new task, more chat, a card changed
        code.write_text("class Thing { int damage = 999; }", encoding="utf8"); (self.ws / "src/main/java/New.java").write_text("class New {}", encoding="utf8")
        gone = next(p for p in self.ws.rglob("*") if p.is_file() and p != code and "java/New" not in p.as_posix()); gone.unlink()
        tid = request_change(self.store, "s_mod", "spitter", "much faster")["task"]
        dispatch(self.store, "s_mod", task_id=tid, provider=FakeProvider(handoff(tid, card=False)))
        chat.send(self.store, "s_mod", "after")
        self.assertNotEqual(self.snapshot(), (files, record))
        out = backups.restore(self.store, "s_mod", made["id"])
        self.assertEqual(out["restored"], made["id"]); self.assertEqual(self.snapshot(), (files, record), "the same files and the same record as when the backup was made")
        self.assertEqual(code.read_text(encoding="utf8"), "class Thing { int damage = 2; }"); self.assertFalse((self.ws / "src/main/java/New.java").exists()); self.assertTrue(gone.exists())
        self.assertNotIn(tid, [t["id"] for t in self.store.tasks("s_mod")])
        kinds = [e["kind"] for e in self.store.events("s_mod", 5)]; self.assertIn("BACKUP_RESTORED", kinds)

    def test_a_restore_can_be_undone_because_the_present_is_backed_up_first(self):
        first = backups.create(self.store, "s_mod", "first")
        marker = self.ws / "notes.txt"; marker.write_text("work I did after", encoding="utf8")
        out = backups.restore(self.store, "s_mod", first["id"]); self.assertFalse(marker.exists())
        listed = backups.listing(self.store, "s_mod")
        undo = next(b for b in listed if b["id"] == out["undo"]); self.assertTrue(undo["automatic"]); self.assertEqual(undo["note"], f"before restoring {first['id']}")
        backups.restore(self.store, "s_mod", out["undo"])
        self.assertEqual(marker.read_text(encoding="utf8"), "work I did after")

    def prepare_restore(self):
        bid = backups.create(self.store, "s_mod")["id"]
        self.store.set_setting("s_mod", "current", True)
        for name in ("src/Latest.java", "build/libs/latest.jar", "run/saves/World/level.dat",
                     ".mod-orchestra/imports/local.png"):
            target = self.ws / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"latest")
        return bid

    def test_interrupted_install_returns_original_files_and_record(self):
        bid = self.prepare_restore()
        before = self.snapshot()
        unrelated = self.home / "s_mod" / (".restoring-" + bid) / "mine.txt"
        unrelated.parent.mkdir()
        unrelated.write_text("mine")
        original = backups._move_entry

        def interrupt(source, *args, **kw):
            original(source, *args, **kw)
            if source.name == "new":
                raise KeyboardInterrupt

        with patch.object(backups, "_move_entry", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            backups.restore(self.store, "s_mod", bid)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(unrelated.read_text(), "mine")
        self.assertFalse(list(self.home.glob("s_mod/.restore-*")))
        self.assertIsNone(self.store.get_setting("s_mod", "execution_lock"))
        self.assertEqual(len(backups.listing(self.store, "s_mod")), 2)

    def test_restore_event_failure_rolls_back_completed_file_swap(self):
        bid = self.prepare_restore()
        before = self.snapshot()
        original = self.store.event

        def fail(con, pid, actor, kind, *args, **kw):
            if kind == "BACKUP_RESTORED":
                raise OSError("database error")
            return original(con, pid, actor, kind, *args, **kw)

        with patch.object(self.store, "event", side_effect=fail), self.assertRaisesRegex(OSError, "database error"):
            backups.restore(self.store, "s_mod", bid)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(list(self.home.glob("s_mod/.restore-*")))

    def test_interruption_after_restore_commit_keeps_new_files_and_rows_together(self):
        before = self.snapshot()
        bid = backups.create(self.store, "s_mod")["id"]
        self.store.set_setting("s_mod", "current", True)
        (self.ws / "src/Latest.java").write_text("newer")
        original = self.store.event

        def interrupt():
            raise KeyboardInterrupt

        def schedule(con, pid, actor, kind, *args, **kw):
            if kind == "BACKUP_RESTORED":
                con.after_commit.append(interrupt)
            return original(con, pid, actor, kind, *args, **kw)

        with patch.object(self.store, "event", side_effect=schedule), self.assertRaises(KeyboardInterrupt):
            backups.restore(self.store, "s_mod", bid)
        self.store = Store(self.db)
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(self.store.get_setting("s_mod", "execution_lock"))
        self.assertFalse(list(self.home.glob("s_mod/.restore-*")))
        undo = next(b for b in backups.listing(self.store, "s_mod") if b["automatic"])
        backups.restore(self.store, "s_mod", undo["id"])
        self.assertTrue(self.store.get_setting("s_mod", "current"))
        self.assertEqual((self.ws / "src/Latest.java").read_text(), "newer")

    def test_unpack_failure_preserves_unrelated_entries_in_recovery_folder(self):
        bid = self.prepare_restore()
        before = self.snapshot()
        original = backups.shutil.copyfileobj

        def interrupt(source, output, *args, **kw):
            scratch = next(self.home.glob("s_mod/.restore-*"), None)
            if scratch is None:
                return original(source, output, *args, **kw)
            (scratch / "old/unrelated").write_bytes(b"mine")
            output.write(b"partial")
            raise OSError("extraction failed")

        with patch.object(backups.shutil, "copyfileobj", side_effect=interrupt), self.assertRaisesRegex(OSError, "extraction failed"):
            backups.restore(self.store, "s_mod", bid)
        self.assertEqual(self.snapshot(), before)
        scratch = next(self.home.glob("s_mod/.restore-*"))
        self.assertEqual((scratch / "old/unrelated").read_bytes(), b"mine")
        self.assertFalse((scratch / "new").exists())

    def test_locked_rollback_resumes_on_confirmed_recovery(self):
        bid = self.prepare_restore()
        before = self.snapshot()
        original = backups._move_entry

        def lock(source, target, name, *args, **kw):
            if source.name == "new" or (source.name == "old" and name == "src"):
                raise PermissionError("locked")
            original(source, target, name, *args, **kw)

        with patch.object(backups, "_move_entry", side_effect=lock), self.assertRaisesRegex(StateError, "recover"):
            backups.restore(self.store, "s_mod", bid)
        reopened = Store(self.db)
        self.assertTrue(reopened.get_setting("s_mod", "execution_lock")["uncertain"])
        with self.assertRaises(StateError):
            reconcile_execution(reopened, "s_mod", confirmed_stopped=False)
        # A new file in the way is never overwritten during recovery.
        (self.ws / "src").write_text("mine")
        with self.assertRaises(StateError):
            reconcile_execution(reopened, "s_mod", confirmed_stopped=True)
        self.assertEqual((self.ws / "src").read_text(), "mine")
        (self.ws / "src").unlink()
        reconcile_execution(reopened, "s_mod", confirmed_stopped=True)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(list(self.home.glob("s_mod/.restore-*")))
        self.assertIsNone(reopened.get_setting("s_mod", "execution_lock"))

    def test_recreated_project_refuses_old_backup_before_taking_safety_copy(self):
        bid = backups.create(self.store, "s_mod")["id"]
        with self.store.tx() as con:
            con.execute("UPDATE projects SET created_at=created_at+1 WHERE id='s_mod'")
        with self.assertRaisesRegex(StateError, "not of this project"):
            backups.restore(self.store, "s_mod", bid)
        self.assertEqual([item["id"] for item in backups.listing(self.store, "s_mod")], [bid])

    def test_caches_and_worlds_are_neither_taken_nor_touched(self):
        for name in backups.LEFT_OUT:
            (self.ws / name / "deep").mkdir(parents=True); (self.ws / name / "deep/keep.bin").write_bytes(b"x" * 10)
        made = backups.create(self.store, "s_mod")
        with zipfile.ZipFile(self.home / "s_mod" / f"{made['id']}.zip") as z:
            names = z.namelist()
        self.assertFalse([n for n in names if n.startswith("workspace/") and n.split("/")[1] in backups.LEFT_OUT]); self.assertIn("state.json", names); self.assertIn("manifest.json", names)
        (self.ws / "run/deep/world.dat").write_bytes(b"a world made after the backup")
        backups.restore(self.store, "s_mod", made["id"])
        self.assertEqual((self.ws / "run/deep/world.dat").read_bytes(), b"a world made after the backup", "a world is never lost to a restore")
        for name in backups.LEFT_OUT:
            self.assertTrue((self.ws / name / "deep/keep.bin").exists())

    def test_listing_newest_first_and_deleting_one(self):
        self.assertEqual(backups.listing(self.store, "s_mod"), [])
        with patch.object(backups.time, "strftime", side_effect=["20260101-000001", "20260101-000002"]):
            a = backups.create(self.store, "s_mod", "a"); b = backups.create(self.store, "s_mod", "b")
        (self.home / "s_mod" / "stranger.zip").write_bytes(b"not a zip")
        self.assertEqual([x["id"] for x in backups.listing(self.store, "s_mod")], [b["id"], a["id"]])
        self.assertEqual(backups.remove(self.store, "s_mod", a["id"]), {"deleted": a["id"]})
        self.assertEqual([x["note"] for x in backups.listing(self.store, "s_mod")], ["b"])

    def test_restore_cannot_replay_a_grant_or_resurrect_verification_or_locks(self):
        self.enterContext(fake_jdk())
        pid = "s_mod"
        grant = build.request_build(self.store, pid)["id"]
        self.store.decide_approval(grant, True)
        build.request_build(self.store, pid)
        self.store.set_setting(pid, "update_pair", {"project": pid})
        self.store.add_evidence(pid, "UPDATE_REHEARSAL", "controller", "test", artifact_sha256=None,
                                manifest_sha256=None, payload={})
        bid = backups.create(self.store, pid)["id"]
        # Older snapshots may contain live settings. The restore must ignore them.
        path = self.home / pid / f"{bid}.zip"
        with zipfile.ZipFile(path) as src:
            entries = {name: src.read(name) for name in src.namelist()}
        snapshot = json.loads(entries["state.json"])
        self.assertFalse(any(r["key"] in ("execution_lock", "update_pair") for r in snapshot["project_settings"]))
        for key in ("execution_lock", "update_pair"):
            snapshot["project_settings"].append({"project_id": pid, "key": key, "value_json": '{"old":true}'})
        entries["state.json"] = json.dumps(snapshot)
        with zipfile.ZipFile(path, "w") as out:
            for name, data in entries.items():
                out.writestr(name, data)
        with patch.object(build, "run_logged", side_effect=OSError("test double")) as runner:
            with self.assertRaises(OSError):
                build.build_project(self.store, pid, grant)
            with execution(self.store, pid, "build"):
                with self.assertRaises(StateError):
                    backups.restore(self.store, pid, bid)
                with self.assertRaises(StateError):
                    backups.create(self.store, pid)
            backups.restore(self.store, pid, bid)
            self.assertEqual([a["state"] for a in self.store.approvals(pid)], ["DENIED", "DENIED"])
            self.assertIsNone(self.store.get_setting(pid, "execution_lock"))
            self.assertIsNone(self.store.get_setting(pid, "update_pair"))
            self.assertEqual(self.store.evidence(pid), [])
            with self.assertRaises(StateError):
                build.build_project(self.store, pid, grant)
            runner.assert_called_once()

    def test_what_is_refused(self):
        made = backups.create(self.store, "s_mod")
        for bad in ("", "../x", "nope", "20260101-000001-abc/../../x"):
            with self.assertRaises((InputError, StateError), msg=bad):
                backups.restore(self.store, "s_mod", bad)
        with self.assertRaises(StateError):
            backups.create(self.store, "no_such_project")
        tid = request_change(self.store, "s_mod", "spitter", "x")["task"]
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='RUNNING' WHERE id=?", (tid,))
        for act in (lambda: backups.create(self.store, "s_mod"), lambda: backups.restore(self.store, "s_mod", made["id"])):
            with self.assertRaisesRegex(StateError, "A worker is running"):
                act()
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='READY' WHERE id=?", (tid,))
        # a backup that tries to write outside the workspace, or into a folder a backup does not own, is refused whole
        evil = self.home / "s_mod" / "20270101-000000-evl.zip"
        with zipfile.ZipFile(self.home / "s_mod" / f"{made['id']}.zip") as src, zipfile.ZipFile(evil, "w") as z:
            m = json.loads(src.read("manifest.json")) | {"id": "20270101-000000-evl"}
            z.writestr("manifest.json", json.dumps(m)); z.writestr("state.json", src.read("state.json")); z.writestr("workspace/../../escaped.txt", "x"); z.writestr("workspace/run/world.dat", "x")
        before = sorted(p.as_posix() for p in self.ws.rglob("*"))
        with self.assertRaisesRegex(StateError, "holds a path it should not"):
            backups.restore(self.store, "s_mod", "20270101-000000-evl")
        self.assertEqual(sorted(p.as_posix() for p in self.ws.rglob("*")), before); self.assertFalse((self.ws.parent / "escaped.txt").exists())

    def test_a_backup_of_another_shape_is_refused_and_nothing_is_lost(self):
        made = backups.create(self.store, "s_mod")
        path = self.home / "s_mod" / f"{made['id']}.zip"
        with zipfile.ZipFile(path) as src:
            rows = json.loads(src.read("state.json")); manifest = src.read("manifest.json")
        rows["tasks"][0]["a_column_from_the_future"] = 1
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("manifest.json", manifest); z.writestr("state.json", json.dumps(rows))
        tasks = len(self.store.tasks("s_mod"))
        with self.assertRaisesRegex(StateError, "another version of the tool"):
            backups.restore(self.store, "s_mod", made["id"])
        self.assertEqual(len(self.store.tasks("s_mod")), tasks, "the record is replaced whole or not at all")


if __name__ == "__main__":
    unittest.main()
