"""Read the signed-in Antigravity CLI's shared model limits on explicit request."""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

from . import broker, provider
from .config import PROJECTS

_OUTPUT_LIMIT = 128 * 1024
_WINDOWS = {"5h": "five_hour", "weekly": "seven_day", "7d": "seven_day", "daily": "daily", "24h": "daily"}
# Only public model group names and time windows. Descriptions, IDs, plan and
# credit details in the same response must never become labels in Settings.
_MODEL_GROUP = re.compile(
    r"(?:Gemini|Claude|GPT)(?: (?:and|&|Gemini|Claude|GPT|models?|Pro|Flash|Lite|Ultra|Opus|Sonnet|Haiku|"
    r"[0-9]{1,2}(?:\.[0-9]{1,2})?))*", re.I | re.ASCII,
)


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _bucket(group: str, bucket: dict) -> dict:
    if not isinstance(bucket, dict):
        raise ValueError
    window = bucket["window"]
    if window in _WINDOWS:
        window = _WINDOWS[window]
    elif not re.fullmatch(r"[1-9][0-9]{0,2}[mhdw]", window):
        raise ValueError
    fraction = bucket.get("remaining_fraction")
    count = bucket.get("remaining_count")
    if fraction is not None and (type(fraction) not in (float, int) or not 0 <= fraction <= 1):
        raise ValueError
    if count is not None and (type(count) is not int or not 0 <= count < 2**53):
        raise ValueError
    if count is None and fraction is None:
        raise ValueError
    reset = bucket.get("reset_time")
    if reset is not None:
        stamp = datetime.fromisoformat(reset)
        if stamp.tzinfo is None:
            raise ValueError
        reset = int(stamp.timestamp())
    return {"group": group, "window": window, "remaining_pct": fraction * 100 if fraction is not None else None,
            "remaining_count": count, "resets_at": reset, "status": "reported"}


def _parse(raw: bytes) -> tuple[str, list[dict]]:
    result = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    if result["status"] != "SUCCESS" or result["command"]["name"] != "usage":
        raise ValueError
    turns = result.get("num_turns", 0)
    if type(turns) is not int or turns != 0:
        raise ValueError
    groups = result["command"]["data"]["groups"]
    if not isinstance(groups, list):
        raise ValueError
    rows = []
    seen = set()
    skipped = False
    for group in groups:
        name = group["name"]
        if len(name) > 64 or not _MODEL_GROUP.fullmatch(name):
            skipped = True
            continue
        buckets = group["buckets"]
        if not isinstance(buckets, list):
            raise ValueError
        for bucket in buckets:
            row = _bucket(name, bucket)
            key = name.casefold(), row["window"]
            if key in seen or len(rows) >= 32:
                raise ValueError
            seen.add(key)
            rows.append(row)
    if skipped:
        return ("partial" if rows else "invalid"), rows
    return ("ok" if rows else "empty"), rows


def read_quota() -> tuple[str, list[dict]]:
    """One bounded account status command. No worker, prompt, persistent log or fallback login."""
    try:
        cli = provider.AntigravityCliProvider()
        if not cli.available():
            return "unavailable", []
        if cli.name in provider.planning_blocked():
            return "blocked", []
        # Suppressing alternate credentials and checking a saved personal
        # login instead could report the wrong account.
        if (any(os.environ.get(key) for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
                                                "GOOGLE_CLOUD_PROJECT", "GOOGLE_GEMINI_BASE_URL"))
                or os.environ.get("AGY_ADC_AUTH", "").lower() in ("true", "1")):
            return "unsupported", []
        env = broker.controlled_env({"NO_BROWSER": "1"})
        for key in ("JAVA_TOOL_OPTIONS", "JAVA_HOME", "GRADLE_OPTS", "GRADLE_USER_HOME"):
            env.pop(key, None)
        with tempfile.TemporaryDirectory(prefix="blockminion-quota-") as directory:
            cwd = Path(directory).resolve()
            if cwd.is_relative_to(PROJECTS.resolve()) or cwd.is_relative_to(Path(__file__).resolve().parents[2]):
                return "blocked", []
            output = cwd / "usage.json"
            run = broker.run_logged([cli.binary, "usage", "--json"], cwd=cwd, log=output, timeout=15, env=env,
                                    max_output_bytes=_OUTPUT_LIMIT)
            if run.get("output_limit"):
                return "invalid", []
            if run["killed"]:
                return "timeout", []
            if run["exit_code"]:
                return "failed", []
            with output.open("rb") as response:
                raw = response.read(_OUTPUT_LIMIT + 1)
    except (OSError, ValueError, RuntimeError):
        return "failed", []
    if len(raw) > _OUTPUT_LIMIT:
        return "invalid", []
    try:
        return _parse(raw)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError, OSError):
        return "invalid", []
