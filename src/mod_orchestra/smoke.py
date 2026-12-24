"""One-use dedicated server and client launches in fresh project-local instances."""
from __future__ import annotations
import os
import re

from .broker import run_logged, run_watch
from .build import launch, request_launch
from .evidence import record_evidence
from .game_assets import client_log, rendered, startup_failure
from .state import Store, StateError

SMOKE_TIMEOUT = int(os.environ.get("CRAFTCTL_SMOKE_TIMEOUT", "600"))
READY = re.compile(r"Done \([\d.]+s\)! For help, type \"help\"")


def request_smoke(store: Store, pid: str) -> dict:
    return request_launch(store, pid, "runServer")


def request_client(store: Store, pid: str, *, version=None, revision=None) -> dict:
    return request_launch(store, pid, "runClient", version=version, revision=revision)


# Logged at ERROR by vanilla for every modded EntityType built without a DataFixer schema entry (Round 4, R6
# scaffold). Harmless outside an IDE run and present for every Fabric mob mod; never a reason to open a repair.
BENIGN = re.compile(r"No data fixer registered for \w+$")


def _mod_errors(text: str, mod_id: str) -> list[str]:
    hits = []
    for line in text.splitlines():
        low = line.lower()
        if ("/error]" in low or "/fatal]" in low or "exception" in low) and mod_id in low and not BENIGN.search(line.strip()):
            hits.append(line.strip()[:300])
    return hits[:20]


def _loaded(text: str, pid: str, version: str) -> bool:
    return bool(re.search(rf"^\s*- {re.escape(pid)} {re.escape(version)}(?:\s|$)", text, re.M))


def server_smoke(store: Store, pid: str, approval_id: str) -> dict:
    with launch(store, pid, approval_id, "runServer", run_watch, timeout=SMOKE_TIMEOUT,
                ready=READY, stop_input="stop\n") as (rec, target, log, version):
        text = log.read_text(encoding="utf8", errors="replace")
        errors = _mod_errors(text, pid)
        loaded = _loaded(text, pid, version)
        passed = (rec["ready"] and loaded and not errors and rec["exit_code"] == 0
                  and not rec.get("timed_out") and not rec.get("killed"))
        result = {"log": str(log), "target": str(target), "ready": rec["ready"], "mod_loaded": loaded,
                  "mod_errors": errors, "exit_code": rec["exit_code"], "duration_s": rec["duration_s"],
                  "status": "SERVER_BOOT_PASS" if passed else "SERVER_BOOT_FAILED"}
        store.add_event(pid, "controller", "SERVER_SMOKE_RESULT", result)
        if result["status"] == "SERVER_BOOT_PASS":
            ev = record_evidence(store, pid, "SERVER_BOOT_PASS", actor="controller",
                                 note=f"dedicated server booted with {pid} loaded; no mod errors in {log.name}")
            result["evidence"] = {"id": ev["id"]}
        else:
            from .repair import open_repair_task
            why = ("mod errors: " + " | ".join(errors[:3])) if errors else ("server did not reach Done" if not rec["ready"] else "mod missing or server did not stop cleanly")
            try:
                result["repair"] = open_repair_task(store, pid, reason=f"server smoke failed: {why}", source="server-smoke")
            except StateError as exc:
                result["repair"] = {"exhausted": True, "error": str(exc)}
        return result


def run_client(store: Store, pid: str, approval_id: str) -> dict:
    """A process exit and a mod-list entry are not game verification."""
    with launch(store, pid, approval_id, "runClient", run_logged, timeout=6 * 3600) as (rec, target, log, version):
        text = client_log(log)
        loaded = _loaded(text, pid, version)
        mods = re.search(r"Loading (\d+) mods", text)
        if rec.get("killed") or rec.get("timed_out"):
            reason = "CLIENT_TIMEOUT"
        elif rec["exit_code"] != 0:
            reason = "CLIENT_FAILED" if loaded else startup_failure(text)
        elif not rendered(text, pid, version):
            reason = "CLIENT_EARLY_EXIT"
        else:
            reason = "NONE"
        ok = reason == "NONE"
        result = {"project": pid, "exit_code": rec["exit_code"], "duration_s": rec["duration_s"], "mod_loaded": loaded,
                  "mods_loaded": int(mods.group(1)) if mods else None, "log": str(log), "target": str(target),
                  "status": "CLIENT_CLOSED" if ok else "CLIENT_FAILED", "reason": reason}
        store.add_event(pid, "controller", "CLIENT_RUN", result)
        result["next"] = ([f'craftctl evidence {pid} CLIENT_BOOT_PASS --note "<observed boot of {pid} {version}>"',
                           f'craftctl evidence {pid} CONTENT_VERIFIED --note "<exactly what you saw>"']
                          if ok else ["Client failed or the selected mod did not load. Check the log."])
        return result
