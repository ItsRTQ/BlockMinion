"""A build can be downloadable without being a verified world update.

The future isolated rehearsal controller owns both the selection and the
UPDATE_REHEARSAL record. Neither is accepted from HTTP, agents or user evidence.
"""
from __future__ import annotations
import re

from .config import SUPPORTED_PROFILE
from .state import Store


def _hash(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{64}", value))


def _version(side) -> bool:
    return (isinstance(side, dict) and side.get("profile") == SUPPORTED_PROFILE
            and isinstance(side.get("version"), str) and bool(side["version"].strip())
            and type(side.get("schema")) is int and side["schema"] >= 1
            and all(_hash(side.get(k)) for k in ("revision", "jar", "dependencies")))


def _matches(report, expected: str, phases: tuple[str, ...]) -> bool:
    # Digests cover the complete normalized snapshots, including offline players.
    return (isinstance(report, dict) and _hash(report.get(expected))
            and all(report.get(phase) == report[expected] for phase in phases))


def update_verdict(pid: str, release: dict, pair: dict | None, evidence: list[dict]) -> dict:
    result = {"compatible": False, "source_version": None, "target_version": release.get("version")}
    if not isinstance(pair, dict) or pair.get("project") != pid:
        return result | {"reason": "NO_PAIR"}
    source, target = pair.get("source"), pair.get("target")
    if (not _version(source) or not _version(target) or source["version"] == target["version"]
            or source["schema"] > target["schema"]
            or not all(_hash(pair.get(k)) for k in ("world_server", "checkpoint", "backup", "players"))):
        return result | {"reason": "INVALID_PAIR"}
    result["source_version"] = source["version"]
    if (release["package"]["enabled"] is not True or target["version"] != release["version"]
            or target["revision"] != release["revision"] or target["jar"] != release["artifact_sha256"]):
        return result | {"reason": "STALE_TARGET"}
    # Never combine two partial runs or resurrect an older pass after a failed attempt.
    latest = next((row for row in reversed(evidence)
                   if row.get("level") == "UPDATE_REHEARSAL" and row.get("actor") == "controller"), None)
    report = latest and latest.get("payload")
    if (not isinstance(report, dict) or latest.get("artifact_sha256") != target["jar"]
            or report.get("pair") != pair or not _version((report.get("pair") or {}).get("source"))
            or not _version(report["pair"].get("target"))):
        return result | {"reason": "NO_REHEARSAL"}
    if (report.get("isolated") is not True or report.get("verified_backup") != pair["backup"]
            or report.get("players_compared") != pair["players"]
            or not _matches(report.get("migration"), "expected", ("reconnected", "restarted", "reopened"))
            or report.get("reapplied") is not False):
        return result | {"reason": "MIGRATION_UNVERIFIED"}
    if (report.get("restored_inventory") != pair["backup"]
            or report.get("restored_snapshot") != pair["checkpoint"]
            or report.get("restored_players") != pair["players"]):
        return result | {"reason": "RESTORE_UNVERIFIED"}
    return result | {"compatible": True, "reason": "VERIFIED_PAIR"}


def compatibility(store: Store, pid: str, release: dict, evidence: list[dict]) -> dict:
    return update_verdict(pid, release, store.get_setting(pid, "update_pair"), evidence)
