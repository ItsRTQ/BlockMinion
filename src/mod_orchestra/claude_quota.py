"""Observe Claude Code's own rate_limit_event messages in completed worker streams."""
from __future__ import annotations

import json
import re

from .provider import ClaudeCodeProvider, RunResult


_WINDOWS = {
    None: ("Claude Code", "unspecified"),
    "five_hour": ("Claude Code", "five_hour"),
    "seven_day": ("Claude Code", "seven_day"),
    "seven_day_opus": ("Opus", "seven_day"),
    "seven_day_sonnet": ("Sonnet", "seven_day"),
}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate event field")
    return obj


def _row(info: dict, kind: str | None, status: str) -> dict | None:
    group, window = _WINDOWS[kind]
    reset = info.get("resetsAt", info.get("resets_at"))
    if reset != info.get("resets_at", reset) or (reset is not None and
            (type(reset) is not int or not 0 < reset < 253402300800)):
        return None
    used = info.get("utilization")
    if used is not None and (type(used) not in (int, float) or not 0 <= used <= 1):
        return None
    return dict(group=group, window=window, status=status, resets_at=reset, remaining_count=None,
                remaining_pct=None if used is None else 100 - used * 100)


def _event_rows(info: dict) -> list[dict]:
    status = info.get("status")
    if status not in ("allowed", "allowed_warning", "rejected"):
        return []
    if status == "rejected" and info.get("errorCode") == "credits_required":
        status = "credits_required"
    kind = info.get("rateLimitType", info.get("rate_limit_type"))
    if kind is not None and not isinstance(kind, str):
        return []
    if kind not in _WINDOWS or kind != info.get("rate_limit_type", kind):
        return []  # Overage is billed separately from the included allowance.

    # Claude can report one limit's status alongside several independent balances.
    # Keep the flat reading for older clients or an incomplete matching window.
    flat = _row(info, kind, status)
    windows = info.get("unifiedWindows", info.get("unified_windows"))
    if not isinstance(windows, dict):
        return [flat] if flat else []
    rows = {}
    for key, data in windows.items():
        if key not in _WINDOWS or not isinstance(data, dict) or data.get("utilization") is None:
            continue
        row = _row(data, key, status if key == kind else "reported")
        if row:
            if key == kind and flat and row["resets_at"] is None:
                row["resets_at"] = flat["resets_at"]
            rows[key] = row
    if flat and (kind is not None or not rows or status != "allowed"):
        rows.setdefault(kind, flat)
    return list(rows.values())


def observations(raw: str, session_id: str | None = None) -> list[dict]:
    """Keep the last reading per window. Never treat a result or assistant text as quota."""
    latest = {}
    # Match physical JSON lines only. Large tool results and the command header need no decoding.
    for line in re.finditer(r"^[ \t]*\{[^\n]{0,8192}$", raw, re.MULTILINE):
        if '"rate_limit_event"' not in line[0]:
            continue
        try:
            event = json.loads(line[0], object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            continue
        if event.get("type") != "rate_limit_event" or (session_id and event.get("session_id", session_id) != session_id):
            continue
        info = event.get("rate_limit_info")
        if isinstance(info, dict):
            for row in _event_rows(info):
                latest[row["group"], row["window"]] = row
    return list(latest.values())


def observe(store, provider, result: RunResult, checked_at: float) -> None:
    if not isinstance(provider, ClaudeCodeProvider):
        return
    try:
        rows = observations(result.raw_output, result.session_id)
        if rows:
            from .quota import save_claude
            save_claude(store, rows, checked_at)
    except Exception:
        # Optional telemetry must never fail a worker, repeat a call or change publication.
        pass
