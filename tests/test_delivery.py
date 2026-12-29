"""Exercise both downloads on an inert reviewed build. No Gradle or game execution."""
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import build, delivery, evidence, update_drafts, workflow
from mod_orchestra.config import PROFILE
from mod_orchestra.geckolib import GECKOLIB_VERSION
from mod_orchestra.state import StateError, Store
from release_fixture import fake_jdk, synthetic_build


class Delivery(unittest.TestCase):
    pid = "opal"

    def setUp(self):
        self.enterContext(fake_jdk())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "db.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        project = workflow.new_project(self.store, name="Opal", mod_id=self.pid,
                                       package="com.example.opal", idea="items: gem; hostile mobs: brute")
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        self.root = Path(project["root"])
        synthetic_build(self.store, self.pid)
        self.args = (self.store, self.pid, "1.0.0", build.release_state(self.store, self.pid)["revision"])

    def bundle(self, language="en"):
        name, data = delivery.package_bundle(*self.args, language)
        self.assertEqual(name, f"opal-{self.args[2]}.zip")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return {name: archive.read(name) for name in archive.namelist()}

    def test_only_current_jar_pins_and_non_private_facts_are_shared(self):
        jar, data = build.package_jar(*self.args)
        (self.root / "build/libs/opal-old.jar").write_bytes(b"secret")
        evidence.record_evidence(self.store, self.pid, "CLIENT_BOOT_PASS", actor="user", note="private text")
        evidence.record_evidence(self.store, self.pid, "SERVER_BOOT_PASS", actor="controller")
        files = self.bundle()
        self.assertEqual(set(files), {jar, "INSTALL.txt", "release.json"})
        self.assertEqual(files[jar], data)
        report = json.loads(files["release.json"])
        self.assertEqual(report["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(report["revision"], self.args[-1])
        self.assertEqual(report["requires"], {"Minecraft Java Edition": PROFILE["minecraft"],
                                             "Java": "21", "Fabric Loader": PROFILE["fabric_loader"],
                                             "Fabric API": PROFILE["fabric_api"], "GeckoLib": GECKOLIB_VERSION})
        checks = report["checks"]
        self.assertEqual(checks["client_boot"]["by"], "user")
        self.assertEqual(checks["server_boot"]["by"], "controller")
        self.assertIsNone(checks["gameplay"])
        self.assertIsNone(checks["appearance"])
        self.assertIsNone(checks["verified_update_from"])
        for data in files.values():
            self.assertNotIn(b"private text", data)
            self.assertNotIn(self.root.parent.parent.name.encode(), data)
        guide = files["INSTALL.txt"].decode()
        for phrase in ("client", "server", "Rollback", "Update", "unverified", report["sha256"]):
            self.assertIn(phrase, guide)
        spanish = self.bundle("es")
        self.assertIn("Recuperación", spanish["INSTALAR.txt"].decode())
        self.assertEqual(spanish["release.json"], files["release.json"])

    def test_update_links_the_saved_build_without_claiming_compatibility(self):
        first = json.loads(self.bundle()["release.json"])
        self.assertIsNone(first["previous_build"])
        draft = update_drafts.start(self.store, self.pid, confirmed=True,
                                    version=first["version"], revision=first["revision"])
        synthetic_build(self.store, self.pid)
        self.args = (self.store, self.pid, draft["version"], build.release_state(self.store, self.pid)["revision"])
        files = self.bundle()
        second = json.loads(files["release.json"])
        self.assertEqual(second["previous_build"], {k: first[k] for k in ("version", "revision", "sha256")})
        self.assertNotEqual(second["sha256"], first["sha256"])
        self.assertIsNone(second["checks"]["verified_update_from"])
        self.assertIn(b"Compatibility with previous worlds is unverified.", files["INSTALL.txt"])
        for invalid in ({k: v for k, v in draft.items() if k != "base_jar"},
                        draft | {"base_revision": None}, draft | {"base_version": "../private"},
                        draft | {"base_jar": "a" * 64}):
            with patch.object(self.store, "get_setting", return_value=invalid):
                self.assertIsNone(delivery._previous_build(self.store, self.pid, draft["version"]))

    def test_rebuild_resets_observations_and_rejects_previous_revision(self):
        evidence.record_evidence(self.store, self.pid, "CONTENT_VERIFIED", actor="user")
        self.assertEqual(json.loads(self.bundle()["release.json"])["checks"]["gameplay"]["by"], "user")
        synthetic_build(self.store, self.pid)
        with self.assertRaises(StateError):
            self.bundle()
        self.args = (*self.args[:-1], build.release_state(self.store, self.pid)["revision"])
        self.assertIsNone(json.loads(self.bundle()["release.json"])["checks"]["gameplay"])

    def test_unsupported_language_stale_jar_and_unsupported_dependencies_block_bundle(self):
        with self.assertRaises(StateError):
            self.bundle("../")
        src, _ = build._verified(self.store, self.pid)
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as jar:
            jar.writestr("fabric.mod.json", '{"depends":{"extra":"*"}}')
        with self.assertRaises(StateError):
            delivery._requirements(src, data.getvalue())
        (self.root / "build/libs/opal-1.0.0.jar").write_bytes(b"changed")
        with self.assertRaises(StateError):
            self.bundle()
