"""Approved Fabric GameTests in a fresh isolated instance with explicit EULA consent."""
from __future__ import annotations
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .broker import run_watch
from .build import launch, request_launch
from .evidence import record_evidence
from .execution import safe_path
from .state import Store, StateError

GAMETEST_TIMEOUT = int(os.environ.get("CRAFTCTL_GAMETEST_TIMEOUT", "900"))
FINISHED = re.compile(r"(All \d+ required tests passed|\d+ required tests failed|GameTest.*(?:passed|failed)|BUILD (?:SUCCESSFUL|FAILED))")


def request_gametest(store: Store, pid: str) -> dict:
    return request_launch(store, pid, "runGametest")


def parse_junit(path: Path) -> dict:
    empty = {"found": False, "tests": 0, "failures": 0, "errors": 0, "failed": []}
    if not path.is_file():
        return empty
    if path.stat().st_size > 8 * 1024 * 1024:
        return empty | {"found": True, "parse_error": True}
    try:
        root = ET.parse(path).getroot()
        suites = list(root.iter("testsuite"))
        cases = list(root.iter("testcase"))
        summaries = [root, *suites] if root.tag == "testsuites" else suites
        counts = {k: [int(s.get(k, 0)) for s in summaries] for k in ("failures", "errors", "skipped")}
        if any(n < 0 for values in counts.values() for n in values):
            raise ValueError("Negative JUnit counters")
        inconsistent = any("tests" in s.attrib and int(s.get("tests")) != len(list(s.iter("testcase")))
                           for s in summaries)
    except (ET.ParseError, ValueError, LookupError):
        return empty | {"found": True, "parse_error": True}
    if root.tag not in ("testsuite", "testsuites") or not suites:
        return empty | {"found": True, "parse_error": True}
    failed = []
    for tc in cases:
        f = tc.find("failure") if tc.find("failure") is not None else tc.find("error")
        if f is not None:
            failed.append({"name": tc.get("name", "?"), "message": (f.get("message") or (f.text or "").strip())[:300]})
    executed = sum(c.find("skipped") is None for c in cases)
    return {"found": True, "tests": executed, "failures": max(len(failed), *counts["failures"]),
            "errors": max(counts["errors"]), "failed": failed[:20], "names": [c.get("name", "?") for c in cases][:50],
            "incomplete": inconsistent or any(counts["skipped"]) or executed != len(cases)}


def run_gametest(store: Store, pid: str, approval_id: str) -> dict:
    with launch(store, pid, approval_id, "runGametest", run_watch, timeout=GAMETEST_TIMEOUT,
                ready=FINISHED, stop_input=None) as (rec, target, log, version):
        text = log.read_text(encoding="utf8", errors="replace")
        junit = parse_junit(safe_path(target, "junit.xml"))
        passed = (junit["found"] and junit["tests"] > 0 and not junit.get("incomplete")
                  and not junit["failures"] and not junit["errors"] and rec["exit_code"] == 0
                  and not rec.get("killed") and not rec.get("timed_out"))
        result = {"log": str(log), "target": str(target), "exit_code": rec["exit_code"], "duration_s": rec["duration_s"], "junit": junit,
                  "status": "GAMETEST_PASS" if passed else "GAMETEST_FAILED"}
        store.add_event(pid, "controller", "GAMETEST_RESULT", result)
        if passed:
            ev = record_evidence(store, pid, "GAMETEST_PASS", actor="controller", note=f"{junit['tests']} GameTest(s) passed in a headless server ({log.name})", payload={"junit": junit, "log": str(log), "version": version})
            result["evidence"] = {"id": ev["id"]}
        else:
            from .repair import open_repair_task
            why = ("failing tests: " + "; ".join(f"{f['name']}: {f['message']}" for f in junit["failed"][:4])) if junit["failed"] else \
                  ("no JUnit report produced" if not junit["found"] else f"gradle exit {rec['exit_code']}")
            try:
                result["repair"] = open_repair_task(store, pid, reason=f"GameTests failed: {why}", source="gametest")
                tid = result["repair"].get("task")
                if tid:
                    tail = "\n".join(text.splitlines()[-80:])
                    brief = ["GameTests failed (craftctl gametest). Fix the mod so the tests pass; do not delete or weaken tests.",
                             "Failing tests:"] + [f"- {f['name']}: {f['message']}" for f in junit["failed"]] + ["", f"Log tail ({log.name}):", tail]
                    with store.tx() as con:
                        con.execute("INSERT OR REPLACE INTO task_instructions(task_id, text) VALUES(?,?)", (tid, "\n".join(brief)[:12000]))
            except StateError as exc:
                result["repair"] = {"exhausted": True, "error": str(exc)}
        return result
