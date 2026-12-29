"""Rehearse a built update using only a prior controller-owned test instance.

Check the copied files before allowing a separate, one-use launch. This is
local recovery evidence, never proof of an online player's reconnection.
"""
from __future__ import annotations

import re
import secrets
import shutil
from pathlib import Path

from . import build, workflow
from .evidence import release_jar, sha256_file
from .execution import execution, files_under, safe_path
from .redact import redact
from .save_check import compare, progress
from .state import StateError, Store
from .validation import project_id

_EVENT = "DRAFT_REHEARSAL"
# A legacy rehearsal used a random host on every launch. Check its original
# save again rather than extending an already contaminated replay chain.
_COMPARISON = 2
_CHANGE = "The test copy or release changed. Review the update again."
_LIMIT = 512 * 1024 * 1024
_TASK = {"client": "runClient", "server": "runServer"}


def source_run(store, pid, root):
    """Pin a single, successfully closed launch since the last reviewed build."""
    start = store.events_of(pid, "BUILD_RESULT")[-1]["id"]
    attempts = {e["payload"]["log"]: e["id"] for e in store.events_of(pid, "LAUNCH_ATTEMPT")
                if e["id"] > start and e["actor"] == "controller" and e["payload"].get("log")}
    # A routine server smoke should never supersede a creator's saved game.
    # In each category take the newest eligible instance, client first.
    for event, kind, status in [("CLIENT_RUN", "client", "CLIENT_CLOSED"),
                                ("SERVER_SMOKE_RESULT", "server", "SERVER_BOOT_PASS")]:
        for row in reversed(store.events_of(pid, event)):
            if row["id"] <= start:
                break
            p = row["payload"]
            if (row["actor"] != "controller" or p.get("status") != status or not p.get("mod_loaded")
                    or p.get("exit_code") != 0 or not isinstance(p.get("target"), str)):
                continue
            name = Path(p["target"]).name
            if not re.fullmatch("blockminion-" + _TASK[kind] + "-[1-9][0-9]{0,4}", name):
                continue
            target = root / "run" / name
            log = redact(str(target / "controller.log"))
            if (p["target"] != redact(str(target)) or p.get("log") != log
                    or not start < attempts.get(log, 0) < row["id"]):
                continue
            try:
                if kind == "server":
                    world = safe_path(root, f"run/{name}/world")
                else:
                    saves = safe_path(root, f"run/{name}/saves")
                    if not saves.is_dir():
                        continue
                    worlds = [w for w in saves.iterdir() if safe_path(saves, w.name).is_dir()]
                    if len(worlds) != 1:
                        continue
                    world = worlds[0]
                if safe_path(world, "level.dat").is_file():
                    return {"instance": name, "kind": kind, "world": Store.digest("world", world.name)}
            except (OSError, StateError):
                continue
    return None


def _latest(store, pid, draft, revision):
    events = store.events_of(pid, _EVENT)
    if events:
        e = events[-1]
        p = e["payload"]
        if (e["actor"] == "controller" and p.get("key") == draft["key"]
                and p.get("revision") == revision and p.get("comparison") == _COMPARISON):
            return p | {"event": e["id"]}
    return {}


def view(store, pid, draft, release):
    run, revision = draft.get("base_run"), release.get("revision")
    status = {"source_version": draft["base_version"], "target_version": draft["version"],
              "available": False, "can_prepare": False, "prepared": False,
              "kind": run and run["kind"]}
    if not run:
        return status | {"reason": "NO_SAVE"}
    if not revision or not release.get("package", {}).get("enabled"):
        return status | {"reason": "NEEDS_BUILD"}
    last = _latest(store, pid, draft, revision)
    if last.get("report"):
        status["report"] = last["report"]
    status.update(available=True, prepared=last.get("prepared", False),
                  can_prepare=bool(last.get("replayable") and not last.get("prepared")),
                  reason=last.get("reason", "READY"),
                  revision=Store.digest("rehearsal", [pid, draft, revision, last.get("event")]))
    return status


def _files(root):
    entries = {}
    size = 0
    for path in files_under(root, "."):
        size += path.stat().st_size
        if len(entries) >= 16384 or size > _LIMIT:
            raise StateError("The isolated save exceeds the local rehearsal size limit.")
        entries[path.relative_to(root).as_posix()] = sha256_file(path)
    return entries


def _copy(source, target, manifest):
    target.mkdir(parents=True, exist_ok=False)
    for rel, digest in manifest.items():
        path = safe_path(target, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        with safe_path(source, rel).open("rb") as src, path.open("xb") as dest:
            shutil.copyfileobj(src, dest)
        if sha256_file(path) != digest:
            raise StateError(_CHANGE)
    if _files(target) != manifest:
        raise StateError(_CHANGE)


def _world_files(world):
    files = _files(world)
    if "level.dat" not in files:
        raise StateError(_CHANGE)
    return files


def _replayable(files):
    # Only data files from a controlled 1.21.1 save. No external datapacks,
    # resources.zip, scripts, mods, launch configuration or arbitrary folders.
    return all(re.fullmatch(r"level\.dat(?:_old)?|session\.lock|icon\.png|"
                            r"(?:advancements|stats)/[0-9a-f-]{36}\.json|"
                            r"playerdata/[0-9a-f-]{36}\.dat(?:_old)?|"
                            r"(?:DIM(?:-1|1)/)?(?:(?:region|entities|poi)/[rc]\.-?\d+\.-?\d+\.mc[ac]|"
                            r"data/[\w.-]+\.dat)", name) for name in files)


def _base(pid, draft):
    root = safe_path(workflow.PROJECTS.resolve(), project_id(pid))
    run = draft["base_run"]
    instance = safe_path(root, f'run/{run["instance"]}')
    folder = safe_path(instance, "saves") if run["kind"] == "client" else instance
    world = next((safe_path(folder, p.name) for p in folder.iterdir()
                  if Store.digest("world", p.name) == run["world"]), None)
    if not world:
        raise StateError(_CHANGE)
    jar = release_jar(root, pid, draft["base_version"])
    if sha256_file(jar) != draft["base_jar"]:
        raise StateError(_CHANGE)
    return root, instance, world, jar


def _check(pid, root, draft, outputs):
    stable, instance, world, jar = _base(pid, draft)
    inventory = _world_files(world)
    count, players = progress(world, inventory)
    # Keep private backups in the draft's ignored test area, never under the
    # user's Minecraft profile or inside a dir chosen by HTTP or an event.
    folder = "run/rehearsal-" + secrets.token_hex(8)
    path = safe_path(root, folder)
    path.mkdir(parents=True, exist_ok=False)
    try:
        backup = path / "backup"
        _copy(world, backup / "world", inventory)
        for name in ("config", "mods"):
            directory = safe_path(instance, name)
            if directory.exists():
                _copy(directory, backup / name, _files(directory))
        for source in (jar, safe_path(stable, "gradle.properties"), safe_path(stable, "fabric-profile.lock.json"),
                       safe_path(instance, "server.properties")):
            if source.is_file():
                with source.open("rb") as src, safe_path(backup, source.name).open("xb") as dest:
                    shutil.copyfileobj(src, dest)
                if sha256_file(backup / source.name) != sha256_file(source):
                    raise StateError(_CHANGE)
        saved = _files(backup)
        if saved[jar.name] != draft["base_jar"] or inventory != _world_files(world):
            raise StateError(_CHANGE)
        restored = path / "restored"
        _copy(backup, restored, saved)
        restored_world = restored / "world"
        if progress(restored_world, _world_files(restored_world)) != (count, players):
            raise StateError(_CHANGE)
        workflow.rmtree_long(restored)
        report = {"files": len(saved), "players": count, "player_files_verified": bool(count),
                  "restored": True, "replays": 0, "save_observed": None,
                  "progress_unchanged": None, "player_files_unchanged": None}
        return {"key": draft["key"], "revision": outputs["revision"], "reason": "CHECKED", "folder": folder,
                "jar": outputs["artifact_sha256"], "source_jar": draft["base_jar"],
                "base_revision": draft["base_revision"], "backup": Store.digest("backup", saved),
                "baseline": players, "player_files": _player_files(inventory),
                "world": Store.digest("save", inventory), "report": report, "replayable": _replayable(inventory)}
    except Exception:
        workflow.rmtree_long(path)
        raise


def _player_files(files):
    return Store.digest("offline", {k: v for k, v in files.items() if k.startswith("playerdata/")})


def _copy_source(root, rec):
    backup = safe_path(root, rec["folder"] + "/backup")
    if Store.digest("backup", _files(backup)) != rec["backup"]:
        raise StateError(_CHANGE)
    source = safe_path(root, rec["next"]) if rec.get("next") else safe_path(backup, "world")
    files = _world_files(source)
    if not _replayable(files) or Store.digest("save", files) != rec["world"]:
        raise StateError(_CHANGE)
    return source, files


def _record(store, pid, rec):
    with store.tx() as con:
        con.execute("UPDATE approvals SET state='DENIED' WHERE project_id=? AND kind IN (?,?) "
                    "AND state IN ('PENDING','GRANTED')",
                    (pid, build.OPERATIONS["runClient"], build.OPERATIONS["runServer"]))
        store.event(con, pid, "controller", _EVENT, rec | {"comparison": _COMPARISON})


def rehearse(store, pid, *, revision, confirmed, action="check"):
    if confirmed is not True or action not in ("check", "prepare", "cancel"):
        raise StateError("Confirm the test copy before continuing.")
    with execution(store, pid, "rehearsal"):
        source, outputs = build._verified(store, pid, held=True)
        root = Path(source["root"])
        draft = store.get_setting(pid, "update_draft")
        if not draft:
            raise StateError(_CHANGE)
        state = view(store, pid, draft, outputs | {"package": {"enabled": True}})
        if not state["available"] or revision != state["revision"]:
            raise StateError(_CHANGE)
        rec = _latest(store, pid, draft, outputs["revision"])
        if ((action == "check" and state.get("report"))
                or (action == "prepare" and not state["can_prepare"])):
            raise StateError(_CHANGE)
        if action == "cancel":
            if not state["prepared"]:
                raise StateError(_CHANGE)
            rec["prepared"] = False
        else:
            try:
                if action == "check":
                    rec = _check(pid, root, draft, outputs)
                else:
                    _copy_source(root, rec)
                    rec["prepared"] = True
                if build._verified(store, pid, held=True)[1] != outputs:
                    raise StateError(_CHANGE)
            except (StateError, OSError) as exc:
                _record(store, pid, {"key": draft["key"], "revision": outputs["revision"], "reason": "UNSAFE"})
                raise StateError("Could not verify the copied world and backup. The saved version is unchanged.") from exc
        _record(store, pid, rec)
        return rec["report"]


def launch_binding(store, pid, outputs, task):
    """An armed save only affects its matching launcher. A new event expires old reviews."""
    draft = store.get_setting(pid, "update_draft")
    if not draft or _TASK.get((draft.get("base_run") or {}).get("kind")) != task:
        return None
    rec = _latest(store, pid, draft, outputs["revision"])
    if rec.get("prepared"):
        return {"event": rec["event"], "world": rec["world"], "backup": rec["backup"]}


def seed(store, pid, args):
    """Called under the execution lock after consuming a matching launch approval."""
    draft = store.get_setting(pid, "update_draft")
    rec = _latest(store, pid, draft, args["outputs"]["revision"])
    if not rec.get("prepared") or rec["event"] != args["rehearsal"]["event"]:
        raise StateError(_CHANGE)
    root, target = Path(args["source"]["root"]), Path(args["target"])
    # Retire the copy ticket before touching the new instance. If seeding,
    # launch or observation fails, the next action is a fresh disk check.
    _record(store, pid, {"key": rec["key"], "revision": rec["revision"], "reason": "UNSAFE"})
    source, files = _copy_source(root, rec)
    destination = target / ("saves/Rehearsal" if draft["base_run"]["kind"] == "client" else "world")
    safe_path(root, destination.relative_to(root))
    _copy(source, destination, {k: v for k, v in files.items() if k != "session.lock"})
    return rec, destination, files["level.dat"]


def observe(store, pid, root, seed):
    """Check the newly closed copy. No evidence of a login from a process exit alone."""
    rec, world, before = seed
    try:
        files = _world_files(safe_path(root, world.relative_to(root)))
        _, players = progress(world, files)
        old = rec["report"]
        # Only a changed level.dat signals a new save. Returning from the
        # title screen must not advance the checkpoint or claim a match.
        saved = files["level.dat"] != before
        matched, changed, unlocks = players == rec["baseline"], False, 0
        # A copied checkpoint may already have a legitimate recipe unlock.
        # Compare any raw difference even if this launch never saved a world.
        if old["players"] and (saved or not matched):
            draft = store.get_setting(pid, "update_draft")
            backup = safe_path(root, rec["folder"] + "/backup")
            if Store.digest("backup", _files(backup)) != rec["backup"]:
                raise StateError(_CHANGE)
            original = backup / "world"
            source = safe_path(backup, f"{pid}-{draft['base_version']}.jar")
            target = release_jar(root, pid, draft["version"])
            if sha256_file(source) != rec["source_jar"] or sha256_file(target) != rec["jar"]:
                raise StateError(_CHANGE)
            matched, changed, unlocks = compare(original, _world_files(original), world, files, source, target, pid)
        report = old | {"replays": old["replays"] + 1, "save_observed": saved,
                        "identity_changed": changed, "recipe_unlocks": unlocks if saved else 0}
        for field, matches in (("player_files_unchanged", _player_files(files) == rec["player_files"]),
                               ("progress_unchanged", matched)):
            report[field] = matches if old["players"] and (saved or not matches) else None
        # A different host must never become the pinned identity for a later trial.
        if saved and not changed:
            rec.update(replayable=_replayable(files), next=world.relative_to(root).as_posix(),
                       world=Store.digest("save", files))
        _record(store, pid, rec | {"prepared": False, "report": report})
    except (StateError, OSError):
        _record(store, pid, {"key": rec["key"], "revision": rec["revision"], "reason": "UNSAFE"})
