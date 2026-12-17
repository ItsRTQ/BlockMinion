"""Admission of long UI jobs across projects in one local server."""
from collections import deque
from contextlib import contextmanager
from pathlib import Path
import secrets
import sys
import threading
import time

from .activity import finished_entry
from .state import StateError

GIB = 1024 ** 3
SYSTEM_RESERVE = JOB_ALLOWANCE = 2 * GIB


def available_memory():
    """Available physical bytes, not total RAM or free virtual address space."""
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
    def __init__(self, store, probe=None, retry_seconds=3):
        self.store = store
        self.probe = probe or available_memory
        self.retry_seconds = retry_seconds
        self.changed = threading.Condition()
        self.entries = {}
        self.waiting = deque()
        self.active = set()
        self.finished = deque(maxlen=30)
        saved = store.get_global("minion_limit")
        self.limit = saved if type(saved) is int and 1 <= saved <= 3 else 1

    def configure(self, limit):
        if type(limit) is not int or not 1 <= limit <= 3:
            raise ValueError("Choose 1, 2 or 3 minions.")
        with self.changed:
            self.store.set_global("minion_limit", limit)
            self.limit = limit
            self.changed.notify_all()
            return {"minion_limit": limit}

    @contextmanager
    def idle(self, pid):
        """Keep short project changes atomic with respect to new admissions."""
        with self.changed:
            if pid in self.active or pid in self.waiting:
                raise StateError("A job is already running or queued for this project.")
            yield

    def _reason(self, pid):
        if self.waiting and self.waiting[0] != pid:
            return "Waiting behind another queued project."
        if len(self.active) >= self.limit:
            return "Waiting for a minion to finish."
        try:
            available = self.probe()
        except (OSError, ValueError, IndexError, AttributeError):
            available = None
        if available is None:
            return "Memory unknown. Running one project at a time." if self.active else None
        if available < SYSTEM_RESERVE + JOB_ALLOWANCE * (len(self.active) + 1):
            return "Waiting for more available memory. Close unused apps to free some."
        return None

    def _admit(self, pid, entry):
        reason = self._reason(pid)
        entry["reason"] = reason
        if not reason:
            self.waiting.popleft()
            self.active.add(pid)
            entry.update(queued=False, running=True, started=time.time())
            self.changed.notify_all()

    def submit(self, pid, job, fn, *, synchronous=False):
        with self.idle(pid):
            self.store.project(pid)
            entry = dict(id=secrets.token_hex(12), job=job, queued=True, running=False, result=None, error=None)
            self.waiting.append(pid)
            try:
                self._admit(pid, entry)
                if synchronous and entry["queued"]:
                    raise StateError(entry["reason"])
                if not synchronous:
                    threading.Thread(target=self._run, args=(pid, entry, fn), daemon=True, name=f"{job}-{pid}").start()
            except Exception as exc:
                self._release(pid)
                raise StateError(str(exc)) from exc
            self.entries[pid] = entry
            if not synchronous:
                return dict(project=pid, job=job, started=entry["running"], queued=entry["queued"],
                            id=entry["id"], reason=entry["reason"])
        return self._run(pid, entry, fn, synchronous=True)

    def _release(self, pid):
        if pid in self.waiting:
            self.waiting.remove(pid)
        self.active.discard(pid)
        self.changed.notify_all()

    def cancel(self, pid, job_id):
        with self.changed:
            entry = self.entries.get(pid)
            if not entry or not entry["queued"] or entry["id"] != job_id:
                raise StateError("This job is no longer queued.")
            self._release(pid)
            del self.entries[pid]
            return {"cancelled": True}

    def _run(self, pid, entry, fn, synchronous=False):
        result = error = None
        try:
            with self.changed:
                while entry["queued"]:
                    if self.entries.get(pid) is not entry:
                        return
                    self._admit(pid, entry)
                    if entry["queued"]:
                        self.changed.wait(self.retry_seconds)
            result = fn()
            return result
        except Exception as exc:
            error = str(exc)[:500] or type(exc).__name__
            try:
                self.store.add_event(pid, "controller", "JOB_ERROR", {"job": entry["job"], "error": error[:400]})
            except Exception:
                pass
            if synchronous:
                raise
        finally:
            done = dict(entry, running=False, queued=False, finished=time.time(), result=result, error=error)
            try:
                banner = finished_entry(self.store, pid, done) if "started" in done else None
            except Exception:
                banner = None
            with self.changed:
                if self.entries.get(pid) is entry:
                    self.entries[pid] = done
                    if banner:
                        self.finished.append(banner)
                    self._release(pid)

    def status(self, pid):
        with self.changed:
            entry = self.entries.get(pid)
            if entry:
                elapsed = (entry.get("finished") or time.time()) - entry["started"] if "started" in entry else 0
                return dict(entry, elapsed_s=round(elapsed, 1))

    def activity(self):
        with self.changed:
            return {pid: dict(e) for pid, e in self.entries.items() if e["queued"] or e["running"]}, list(self.finished)
