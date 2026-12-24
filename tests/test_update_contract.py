"""BC-01/02 examples on synthetic JSON only. No game files or runtime migrations."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from mod_orchestra.config import SUPPORTED_PROFILE
from mod_orchestra.compatibility import update_verdict


FIXTURE = Path(__file__).parent / "fixtures" / "update_snapshots.json"
SWORD = "class_quest:ruby_sword"


def example_update(snapshot):
    """Example of staging a single lossless conversion, including offline players."""
    staged = deepcopy(snapshot)
    schema = staged["schema"]
    if type(schema) is not int or schema not in (1, 2):
        raise ValueError("unsupported schema")
    for player in staged["players"].values():
        if type(player["schema"]) is not int or player["schema"] != schema:
            raise ValueError("inconsistent player schema")
        if schema == 1:
            if "rank" not in player or "class_level" in player:
                raise ValueError("ambiguous level conversion")
            player["class_level"] = player.pop("rank")
            player["schema"] = 2
    if schema == 1:
        staged["damage"][SWORD] = 8
        staged["schema"] = 2
    return staged


class UpdateContract(unittest.TestCase):
    def setUp(self):
        self.source = json.loads(FIXTURE.read_text(encoding="utf8"))

    def assert_snapshot_equal(self, actual, expected, path="$"):
        """Compare JSON fields without Python's implicit True == 1 == 1.0."""
        self.assertIs(type(actual), type(expected), path)
        if isinstance(expected, dict):
            self.assertEqual(actual.keys(), expected.keys(), path)
            for key, value in expected.items():
                self.assert_snapshot_equal(actual[key], value, f"{path}.{key}")
        elif isinstance(expected, list):
            self.assertEqual(len(actual), len(expected), path)
            for index, value in enumerate(expected):
                self.assert_snapshot_equal(actual[index], value, f"{path}[{index}]")
        else:
            self.assertEqual(actual, expected, path)

    def assert_preserved(self, observed, *, rollback=False):
        """Compare the entire checkpoint with only the approved target changes."""
        expected = deepcopy(self.source)
        if not rollback:
            expected["schema"] = 2
            expected["damage"][SWORD] = 8
            for record in expected["players"].values():
                record["schema"] = 2
                record["class_level"] = record.pop("rank")
        self.assert_snapshot_equal(observed, expected)

    def test_update_preserves_progress_and_reopening_is_idempotent(self):
        self.assertEqual(self.source["profile"], SUPPORTED_PROFILE)
        checkpoint = deepcopy(self.source)
        target = example_update(self.source)
        self.assert_snapshot_equal(self.source, checkpoint)
        self.assert_preserved(target)
        self.assert_snapshot_equal(example_update(target), target)

    def test_unknown_schema_or_conflicting_keys_leave_source_intact(self):
        for change in ({"schema": 99}, {"class_level": 0}):
            with self.subTest(change=change):
                source = deepcopy(self.source)
                list(source["players"].values())[-1].update(change)
                checkpoint = deepcopy(source)
                with self.assertRaises(ValueError):
                    example_update(source)
                self.assert_snapshot_equal(source, checkpoint)
        with self.assertRaises(ValueError):
            example_update(dict(self.source, schema=99))

    def test_schema_must_be_an_integer_at_both_levels(self):
        for invalid in (True, 1.0, 2.0):
            with self.subTest(schema=invalid):
                source = example_update(self.source) if invalid == 2.0 else deepcopy(self.source)
                with self.assertRaises(ValueError):
                    example_update(source | {"schema": invalid})
                next(iter(source["players"].values()))["schema"] = invalid
                with self.assertRaises(ValueError):
                    example_update(source)

    def test_type_changes_fail_update_and_rollback_comparisons(self):
        for rollback in (False, True):
            checkpoint = self.source if rollback else example_update(self.source)
            for value in (True, 1.0):
                with self.subTest(rollback=rollback, count=value):
                    changed = deepcopy(checkpoint)
                    next(iter(changed["players"].values()))["inventory"][0]["count"] = value
                    with self.assertRaises(AssertionError):
                        self.assert_preserved(changed, rollback=rollback)
            with self.assertRaises(AssertionError):
                self.assert_preserved(checkpoint | {"schema": float(checkpoint["schema"])}, rollback=rollback)

    def test_unapproved_changes_fail_comparison(self):
        target = example_update(self.source)
        for field, value in (
            ("inventory", []), ("equipment", {}), ("xp", 0), ("class_level", 1),
            ("abilities", []), ("data", {}), ("vanilla", {}), ("class", "class_quest:rogue"),
        ):
            with self.subTest(field=field):
                changed = deepcopy(target)
                next(iter(changed["players"].values()))[field] = value
                with self.assertRaises(AssertionError):
                    self.assert_preserved(changed)
        for change in (
            {"players": {}}, {"chest": target["chest"] * 2}, {"mod_id": "other_mod"},
            {"damage": {SWORD: 8, "class_quest:ruby_axe": 10}},
        ):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                self.assert_preserved(target | change)

    def test_rollback_requires_the_original_checkpoint(self):
        self.assert_preserved(deepcopy(self.source), rollback=True)
        with self.assertRaises(AssertionError):
            self.assert_preserved(example_update(self.source), rollback=True)
        with self.assertRaises(AssertionError):
            self.assert_preserved(self.source | {"chest": []}, rollback=True)


class UpdateVerdict(unittest.TestCase):
    def setUp(self):
        self.pid = "class_quest"
        self.release = {"package": {"enabled": True}, "version": "2.0", "revision": "a"*64, "artifact_sha256": "b"*64}
        source = {"profile": SUPPORTED_PROFILE, "version": "1.0", "revision": "1"*64,
                  "schema": 1, "jar": "2"*64, "dependencies": "3"*64}
        self.pair = {"project": self.pid, "source": source,
                     "target": dict(source, version="2.0", revision="a"*64, jar="b"*64, schema=2),
                     "world_server": "c"*64, "checkpoint": "d"*64, "backup": "e"*64, "players": "f"*64}
        self.row = {"actor": "controller", "level": "UPDATE_REHEARSAL", "artifact_sha256": "b"*64,
                    "payload": {"pair": deepcopy(self.pair), "isolated": True, "verified_backup": "e"*64,
                                "players_compared": "f"*64, "reapplied": False,
                                "migration": dict.fromkeys(("expected", "reconnected", "restarted", "reopened"), "4"*64),
                                "restored_inventory": "e"*64, "restored_snapshot": "d"*64, "restored_players": "f"*64}}

    def check(self, *rows):
        return update_verdict(self.pid, self.release, self.pair, list(rows))["compatible"]

    def test_only_complete_trusted_pair_passes(self):
        self.assertTrue(self.check(self.row))
        self.assertFalse(self.check())
        self.assertFalse(self.check(self.row | {"actor": "user"}))
        self.assertFalse(self.check(self.row | {"level": "BUILD_PASS"}))
        self.assertFalse(self.check(self.row | {"payload": {"compatible": True}}))
        self.release["package"]["enabled"] = False
        self.assertFalse(self.check(self.row))

    def test_pair_cannot_be_reused_for_other_versions_saves_or_profiles(self):
        for side in ("source", "target"):
            for field in self.pair[side]:
                with self.subTest(side=side, field=field):
                    row = deepcopy(self.row)
                    row["payload"]["pair"][side][field] = True if field == "schema" else "5"*64
                    self.assertFalse(self.check(row))
        for field in ("project", "checkpoint", "world_server", "backup", "players"):
            row = deepcopy(self.row)
            row["payload"]["pair"][field] = "6"*64
            self.assertFalse(self.check(row))
        self.pair["source"], self.pair["target"] = self.pair["target"], self.pair["source"]
        self.assertFalse(self.check(self.row))

    def test_missing_or_failed_phase_supersedes_pass(self):
        for field in self.row["payload"]:
            with self.subTest(field=field):
                failed = deepcopy(self.row)
                del failed["payload"][field]
                self.assertFalse(self.check(self.row, failed))
        for field in self.row["payload"]["migration"]:
            failed = deepcopy(self.row)
            failed["payload"]["migration"][field] = "7"*64
            self.assertFalse(self.check(self.row, failed))
        for field in ("restored_inventory", "restored_snapshot", "restored_players"):
            failed = deepcopy(self.row)
            failed["payload"][field] = "8"*64
            self.assertFalse(self.check(self.row, failed))
