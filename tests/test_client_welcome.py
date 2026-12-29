"""Welcome preferences cross approved launches. The game instance stays isolated."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import build, smoke, workflow
from mod_orchestra.state import StateError, Store
from release_fixture import fake_jdk, synthetic_build


COMPLETED = "version:3955\nonboardAccessibility:false\n"


class ClientWelcome(unittest.TestCase):
    pid = "pearl"

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "test.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        self.enterContext(patch("mod_orchestra.redact.PROJECTS", base / "projects"))
        project = workflow.new_project(self.store, name="Pearl", mod_id=self.pid, package="local.pearl", idea="items: gem")
        self.root = Path(project["root"])
        self.previous = self.root / "run/blockminion-runClient-1"

    def record_legacy(self, **kwargs):
        result = {"target": str(self.previous), "exit_code": 0, "mod_loaded": True, "status": "CLIENT_CLOSED"}
        self.store.add_event(self.pid, "controller", "CLIENT_RUN", result | kwargs)

    def welcome(self):
        return build._client_welcome(self.store, self.pid, self.root)

    def test_only_completed_welcome_crosses_to_next_approved_directory(self):
        self.enterContext(fake_jdk())
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        synthetic_build(self.store, self.pid, warm=True)
        starts = []

        def run(cmd, *, log, **kwargs):
            target = log.parent
            options = target / "options.txt"
            starts.append(options.read_text() if options.exists() else None)
            self.assertFalse((target / "saves").exists())
            (target / "saves").mkdir()
            options.write_text(COMPLETED + "narrator:2\nlang:es_mx\nshowSubtitles:true\n"
                               "resourcePacks:[\"file/private.zip\"]\nkey_key.jump:key.keyboard.r\n")
            log.write_text("Loading 2 mods\n - pearl 1.0.0\n[Render thread/INFO] (Minecraft) Sound engine started\n")
            return {"exit_code": 0, "duration_s": 1}

        with patch.object(smoke, "run_logged", side_effect=run):
            for _ in range(2):
                approval = smoke.request_client(self.store, self.pid)
                self.store.decide_approval(approval["id"], True)
                self.assertEqual(smoke.run_client(self.store, self.pid, approval["id"])["status"], "CLIENT_CLOSED")
                with self.assertRaises(StateError):
                    smoke.run_client(self.store, self.pid, approval["id"])
        self.assertEqual(starts, [None, COMPLETED + "narrator:2\nlang:es_mx\nshowSubtitles:true\n"])

    def test_unknown_and_failed_sessions_cannot_skip_welcome(self):
        self.previous.mkdir(parents=True)
        (self.previous / "options.txt").write_text(COMPLETED)
        self.assertEqual(self.welcome(), "")
        self.record_legacy(status="CLIENT_FAILED")
        self.record_legacy(target=str(self.root.parent / "run" / self.previous.name))
        self.assertEqual(self.welcome(), "")
        self.record_legacy()
        self.record_legacy(status="CLIENT_FAILED", exit_code=1)
        self.assertEqual(self.welcome(), COMPLETED)

    def test_malformed_incomplete_or_aliased_settings_are_not_copied(self):
        self.previous.mkdir(parents=True)
        self.record_legacy()
        options = self.previous / "options.txt"
        for data in (b"version:3955\nonboardAccessibility:true\n", b"version:3955\n",
                     COMPLETED.encode() + b"onboardAccessibility:true\n", COMPLETED.encode() + b"x" * 131072,
                     b"version:unknown\nonboardAccessibility:false\n", b"\xff"):
            options.write_bytes(data)
            self.assertEqual(self.welcome(), "")
        options.write_text(COMPLETED + "narrator:9\nlang:../../broken\nhighContrast:true\nglintSpeed:nan\n")
        self.assertEqual(self.welcome(), COMPLETED + "highContrast:true\n")
        os.link(options, self.root / "alias.txt")
        self.assertEqual(self.welcome(), "")
