"""FIFO admission for jobs in one local UI server. Only the worker limit persists."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from pathlib import Path
import secrets
import sys
import threading
import time

from .activity import finished_entry
from .redact import redact, redact_obj
from .state import StateError, Store

GIB = 1024 ** 3
SYSTEM_RESERVE = JOB_ALLOWANCE = 2 * GIB
WAIT_REASONS = {
    "fifo": "Waiting behind another queued project.",
    "slot": "Waiting for a minion to finish.",
    "unknown": "Available memory is unknown. Running one minion at a time.",
    "memory": "Waiting for more available memory. Close unused apps to free some.",
}


def available_memory() -> int | None:
    """Physical bytes available now, excluding swap."""
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                        ("other", ctypes.c_uint64 * 5)]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available
    elif sys.platform.startswith("linux"):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    return None


class JobQueue:
    """One outstanding job per project. The condition protects reservations, never execution."""

    def __init__(self, store: Store, probe=None, retry_seconds=3):
        self.store = store
        self.probe = probe or available_memory
        self.retry_seconds = retry_seconds
        self.changed = threading.Condition()
        self.settings_lock = threading.Lock()
        self.entries = {}
        self.waiting = deque()
        self.active = set()
        self.paired = set()
        self.finished = deque(maxlen=30)
        self.closed = False
        saved = store.get_global("minion_limit")
        self.limit = saved if type(saved) is int and 1 <= saved <= 3 else 1

    def configure(self, limit: int) -> dict:
        if type(limit) is not int or not 1 <= limit <= 3:
            raise ValueError("Choose 1, 2 or 3 minions.")
        with self.settings_lock:
            self.store.set_global("minion_limit", limit)
            with self.changed:
                self.limit = limit
                self.changed.notify_all()
        return {"minion_limit": limit}

    def busy(self, pid: str) -> bool:
        with self.changed:
            return pid in self.active or pid in self.waiting

    def _reason(self, pid):
        if self.waiting[0] != pid:
            return "fifo"
        return self._resource_reason()

    def _resource_reason(self):
        used = len(self.active) + len(self.paired)
        if used >= self.limit:
            return "slot"
        try:
            available = self.probe()
        except Exception:
            available = None
        if type(available) is not int or available < 0:
            return "unknown" if self.active else None
        if available < SYSTEM_RESERVE + JOB_ALLOWANCE * (used + 1):
            return "memory"
        return None

    @contextmanager
    def extra_slot(self, pid: str):
        """Borrow a second worker for this controller only. Never queue behind another job."""
        with self.changed:
            entry = self.entries.get(pid)
            granted = (not self.closed and not self.waiting and pid in self.active and pid not in self.paired
                       and entry is not None and entry["job"] == "orchestrate" and entry["running"]
                       and ("stop" not in entry or not entry["stop"].is_set()) and self._resource_reason() is None)
            if granted:
                self.paired.add(pid)
        try:
            yield granted
        finally:
            if granted:
                with self.changed:
                    if self.entries.get(pid) is entry:
                        self.paired.discard(pid)
                        self.changed.notify_all()

    def _admit(self, pid, entry):
        code = self._reason(pid)
        entry.update(reason_code=code, reason=WAIT_REASONS.get(code))
        if code is None:
            self.waiting.popleft()
            self.active.add(pid)
            entry.update(queued=False, running=True, started=time.time())
            self.changed.notify_all()

    def submit(self, pid: str, job: str, fn, *, synchronous=False, stop=None, run_revision=None):
        self.store.project(pid)
        with self.changed:
            if self.closed:
                raise StateError("This server is shutting down.")
            if self.busy(pid):
                raise StateError("A job is already running or queued for this project.")
            entry = dict(id=secrets.token_hex(12), job=job, queued=True, running=False, result=None, error=None)
            if stop is not None:
                entry.update(stop=stop, run_revision=run_revision)
            self.waiting.append(pid)
            try:
                self._admit(pid, entry)
                if synchronous and entry["queued"]:
                    raise StateError(entry["reason"])
                if not synchronous:
                    threading.Thread(target=self._run, args=(pid, entry, fn), daemon=True, name=f"{job}-{pid}").start()
            except Exception as exc:
                self._release(pid)
                raise StateError(redact(str(exc))) from exc
            self.entries[pid] = entry
            if not synchronous:
                return dict(project=pid, job=job, id=entry["id"], started=entry["running"],
                            started_at=entry.get("started"), **self._waiting_status(pid, entry))
        return self._run(pid, entry, fn, synchronous=True)

    def _release(self, pid):
        if pid in self.waiting:
            self.waiting.remove(pid)
        self.active.discard(pid)
        self.paired.discard(pid)
        self.changed.notify_all()

    def cancel(self, pid: str, job_id: str) -> dict:
        with self.changed:
            entry = self.entries.get(pid)
            if not entry or not entry["queued"] or entry["id"] != job_id:
                raise StateError("This job is no longer queued.")
            self._release(pid)
            del self.entries[pid]
            return {"cancelled": True}

    def close(self):
        """A stopped UI server may never admit another queued request."""
        with self.changed:
            self.closed = True
            for pid in self.waiting:
                del self.entries[pid]
            self.waiting.clear()
            self.changed.notify_all()

    def stop(self, pid: str, run_revision: str) -> dict:
        with self.changed:
            entry = self.entries.get(pid)
            if (not entry or not entry["running"] or "stop" not in entry
                    or not run_revision or entry["run_revision"] != run_revision):
                raise StateError("This plan is no longer running.")
            entry["stop"].set()
            return {"stop_requested": True}

    def forget(self, pid: str):
        """Discard stale completion data on a workspace switch or deletion."""
        with self.changed:
            if self.busy(pid):
                raise StateError("A job is already running or queued for this project.")
            self.entries.pop(pid, None)
            self.finished = deque((e for e in self.finished if e["project"] != pid), maxlen=self.finished.maxlen)

    def _run(self, pid, entry, fn, synchronous=False):
        with self.changed:
            while entry["queued"]:
                if self.entries.get(pid) is not entry:  # cancelled, possibly already replaced
                    return
                self._admit(pid, entry)
                if entry["queued"]:
                    self.changed.wait(self.retry_seconds)
        result = error = None
        try:
            result = redact_obj(fn())
            return result
        except Exception as exc:
            error = redact(str(exc))[:500] or type(exc).__name__
            try:
                self.store.add_event(pid, "controller", "JOB_ERROR", {"job": entry["job"], "error": error[:400]})
            except Exception:
                pass
            if synchronous:
                raise
        finally:
            done = dict(entry, running=False, finished=time.time(), result=result, error=error)
            try:
                banner = finished_entry(self.store, pid, done)
            except Exception:
                banner = None  # an unavailable activity record must never hold a slot
            with self.changed:
                self.entries[pid] = done
                if banner:
                    self.finished.append(banner)
                self._release(pid)

    def _waiting_status(self, pid, entry):
        if entry["queued"]:
            return dict(queued=True, position=self.waiting.index(pid) + 1,
                        reason=entry["reason"], reason_code=entry["reason_code"])
        return {"queued": False, "pair_reserved": pid in self.paired}

    def status(self, pid: str) -> dict | None:
        with self.changed:
            e = self.entries.get(pid)
            if not e:
                return None
            result = e["result"]
            reason = result.get("reason") if isinstance(result, dict) else None
            if e["error"]:
                reason = {"run-client": "CLIENT_FAILED", "prepare-assets": "ASSETS_FAILED"}.get(e["job"])
            controls = {"run_revision": e["run_revision"], "stop_requested": e["stop"].is_set()} if "stop" in e else {}
            elapsed = (e.get("finished") or time.time()) - e["started"] if "started" in e else 0
            return {"id": e["id"], "job": e["job"], "started_at": e.get("started"), "running": e["running"],
                    "elapsed_s": round(elapsed, 1), "result": result, "reason": reason, "error": e["error"],
                    **controls, **self._waiting_status(pid, e)}

    def activity(self):
        with self.changed:
            live = {pid: dict(id=e["id"], job=e["job"], started=e.get("started"), running=e["running"],
                              **self._waiting_status(pid, e))
                    for pid, e in self.entries.items() if e["queued"] or e["running"]}
            return live, list(self.finished)
