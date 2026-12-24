"""Verification evidence levels (DEVELOPMENT_PATH R1).

Static validation says the generated files are intact. Evidence says what was actually
*observed*: a JAR produced, a client that loaded the mod, a dedicated server that booted,
content that behaved in-game. Only a successful approved controller build enables a release.
Server and GameTest checks can produce controller observations. Only the user confirms
client boot or gameplay. A later build starts a new observation window.
"""
from __future__ import annotations
import hashlib
import json
import zipfile
from pathlib import Path
from .state import Store, StateError
from .fabric import validate_generated
from .execution import safe_path, files_under

LEVELS = ("BUILD_PASS", "GAMETEST_PASS", "CLIENT_BOOT_PASS", "SERVER_BOOT_PASS", "CONTENT_VERIFIED")
USER_ONLY_LEVELS = ("CLIENT_BOOT_PASS", "CONTENT_VERIFIED")  # SERVER_BOOT_PASS may come from craftctl server-smoke (controller observed the log)
GAME_LEVELS = frozenset(USER_ONLY_LEVELS)
# Project statuses in which evidence may be attached (source must exist and be unchanged).
EVIDENCE_STATUSES = ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest_digest(root: Path) -> str:
    manifest = safe_path(root, ".mod-orchestra/generation-manifest.json")
    if not manifest.is_file():
        raise StateError("No generated source; evidence needs a generated workspace")
    return sha256_file(manifest)


def find_built_jar(root: Path, mod_id: str) -> Path | None:
    libs = root / "build" / "libs"
    if not libs.is_dir():
        return None
    jars = sorted(j for j in libs.glob(f"{mod_id}-*.jar") if not j.name.endswith(("-sources.jar", "-dev.jar")))
    return jars[-1] if jars else None


def release_jar(root: Path, pid: str, version: str) -> Path:
    """The controller never accepts a user path, glob, classifier or earlier version for delivery."""
    return safe_path(root, Path("build/libs") / f"{pid}-{version}.jar")


def inspect_outputs(root: Path, pid: str, version: str) -> dict:
    """Bind the distributable plus Loom's development runtime to the same successful build."""
    jar = release_jar(root, pid, version)
    if not jar.is_file() or not 0 < jar.stat().st_size <= 256 * 1024 * 1024:
        raise StateError("The expected release JAR is absent, empty or too large.")
    try:
        with zipfile.ZipFile(jar) as archive:
            if archive.namelist().count("fabric.mod.json") != 1 or archive.getinfo("fabric.mod.json").file_size > 1024 * 1024:
                raise StateError("Missing or ambiguous Fabric metadata in the release JAR.")
            if not any(info.filename.endswith(".class") and info.file_size for info in archive.infolist()):
                raise StateError("The release JAR contains no compiled mod classes.")
            meta = json.loads(archive.read("fabric.mod.json"))
        if not isinstance(meta, dict) or meta.get("id") != pid or meta.get("version") != version:
            raise StateError("The release JAR does not match the selected mod and version.")
    except (ValueError, zipfile.BadZipFile, RuntimeError) as exc:
        raise StateError("Invalid release JAR.") from exc
    files = {path.relative_to(root).as_posix(): sha256_file(path)
             for directory in ("build/classes", "build/resources") for path in files_under(root, directory)}
    if "build/resources/main/fabric.mod.json" not in files or not any(k.endswith(".class") for k in files):
        raise StateError("Missing compiled mod classes or resources. Request a fresh build.")
    dev = json.loads((root / "build/resources/main/fabric.mod.json").read_text(encoding="utf8"))
    if not isinstance(dev, dict) or dev.get("id") != pid or dev.get("version") != version:
        raise StateError("The compiled resources do not match the selected mod and version.")
    return {"artifact_sha256": sha256_file(jar), "runtime": Store.digest("loom", files)}


def current_evidence_ids(store: Store, pid: str, root: Path, rows: list[dict] | None = None) -> set[int]:
    """A new build starts a new observation window even for identical source and identical bytes."""
    rows = store.evidence(pid) if rows is None else rows
    latest = next((e for e in reversed(rows) if e["level"] == "BUILD_PASS"), None)
    if not latest or store.project(pid)["status"] not in ("BUILD_PASSED_GAME_UNTESTED", "GAME_VERIFIED"):
        return set()
    try:
        digest = manifest_digest(root)
    except (StateError, OSError):
        return set()
    if latest["manifest_sha256"] != digest:
        return set()
    return {e["id"] for e in rows if e["id"] >= latest["id"] and e["manifest_sha256"] == digest}


def levels_for_current_source(store: Store, pid: str, root: Path) -> set[str]:
    rows = store.evidence(pid)
    current = current_evidence_ids(store, pid, root, rows)
    return {e["level"] for e in rows if e["id"] in current and e["level"] in LEVELS}


def derive_status(current: str, levels: set[str]) -> str:
    if GAME_LEVELS <= levels and "BUILD_PASS" in levels:
        return "GAME_VERIFIED"
    if "BUILD_PASS" in levels and current in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"):
        return "BUILD_PASSED_GAME_UNTESTED"
    return current


def record_evidence(store: Store, pid: str, level: str, *, actor: str, note: str = "",
                    jar: Path | None = None, payload: dict | None = None) -> dict:
    if level not in LEVELS:
        raise StateError(f"Unknown evidence level {level!r}; expected one of {', '.join(LEVELS)}")
    if actor != "user" and level in USER_ONLY_LEVELS:
        raise StateError(f"{level} can only be recorded by the user; the controller never observes the game client")
    if level == "SERVER_BOOT_PASS" and actor not in ("user", "controller"):
        raise StateError("SERVER_BOOT_PASS is recorded by the user or by craftctl server-smoke, never by a worker")
    proj = store.project(pid)
    if proj["status"] not in EVIDENCE_STATUSES:
        raise StateError(f"Evidence cannot be attached in status {proj['status']}")
    if proj["status"] == "BUILD_FAILED" and not (actor == "controller" and level == "BUILD_PASS"):
        raise StateError("A failed build requires a new approved controller build before recording evidence.")
    root = Path(proj["root"])
    checked = validate_generated(root)
    if checked["status"] != "PASS":
        raise StateError("Generated files changed since generation; evidence must describe unmodified source: "
                         + "; ".join(checked["problems"][:5]))
    manifest_hash = manifest_digest(root)
    if level != "BUILD_PASS":
        if "BUILD_PASS" not in levels_for_current_source(store, pid, root):
            raise StateError(f"{level} needs a prior BUILD_PASS on this exact source. If you built by hand, record it first: "
                             f"craftctl evidence {pid} BUILD_PASS --jar <path-to-jar>")
    artifact = None
    if jar is None and level == "BUILD_PASS":
        jar = find_built_jar(root, pid)
    if jar is not None:
        jar = Path(jar)
        if not jar.is_file():
            raise StateError(f"JAR not found: {jar}")
        artifact = sha256_file(jar)
    row = store.add_evidence(pid, level, actor, note, artifact_sha256=artifact,
                             manifest_sha256=manifest_hash,
                             payload=dict(payload or {}, jar=str(jar) if jar else None))
    levels = {"BUILD_PASS"} if level == "BUILD_PASS" else levels_for_current_source(store, pid, root)
    if level == "CONTENT_VERIFIED":
        tid = pid + ":GAME"
        lease = store.claim(tid, "user", ttl=60)
        if lease:
            store.finish(tid, "user", lease["version"], [{"kind": "CONTENT_VERIFIED", "value": f"Evidence #{row['id']} {note[:200]}"}])
    new_status = derive_status(proj["status"], levels)
    if new_status != proj["status"]:
        store.update_project(pid, status=new_status)
    row["project_status"] = new_status
    return row
