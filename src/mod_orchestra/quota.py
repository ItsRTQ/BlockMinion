"""Device-local quota readings. Only an explicit Antigravity refresh invokes a CLI."""
from __future__ import annotations

from threading import Lock
import time

from .conversation import ConversationTransaction
from .dispatch import provider_by_name, provider_name_for
from .provider import MODEL_NAME, ROLES_WITH_TASKS
from .validation import InputError

AGY = "antigravity-cli"
CLAUDE = "claude-code"
GEMINI = "gemini-cli"
_PROVIDERS = (AGY, CLAUDE, GEMINI)
_WINDOWS = ("unspecified", "five_hour", "daily", "seven_day")
_REFRESH = Lock()


def _models(db, provider):
    """Names configured on this device. Never infer which quota pool a model draws from."""
    default = db.get_global("model:" + provider.name) or provider.model
    roles = db.get_global("role_models:" + provider.name) or {}
    names = [default, *(roles.get(role) for role in ROLES_WITH_TASKS)]
    return list(dict.fromkeys(name for name in names if isinstance(name, str) and MODEL_NAME.fullmatch(name)))


def snapshot(store):
    """Reading Settings, including after a language change, never checks an account."""
    providers = {}
    adapters = [provider_by_name(name) for name in _PROVIDERS]
    with store.tx() as con:
        db = ConversationTransaction(store, con)
        current = provider_name_for(db)
        for adapter in adapters:
            name = adapter.name
            providers[name] = {
                "available": adapter.available(),
                "models": _models(db, adapter),
                "rows": db.get_global("quota:" + name, []),
            }
        providers[AGY]["partial"] = db.get_global("quota:agy-partial", False)
        providers[AGY]["last_check_failed"] = db.get_global("quota:agy-last-check-failed", False)
    return {"current": current, "providers": providers}


def _record(db, provider, rows, checked_at, *, source="cli"):
    # A Claude event can report a subset of windows. Preserve other windows, including
    # concurrent worker observations and user-entered readings of the same limit.
    key = "quota:" + provider
    entries = {(r["source"], r["group"], r["window"]): r for r in db.get_global(key, [])}
    for row in rows:
        identity = source, row["group"], row["window"]
        if identity not in entries or entries[identity]["checked_at"] <= checked_at:
            entries[identity] = dict(row, source=source, checked_at=checked_at)
    db.set_global(key, list(entries.values()))


def save_claude(store, rows, checked_at):
    if rows:
        with store.tx() as con:
            _record(ConversationTransaction(store, con), CLAUDE, rows, checked_at)


def refresh(store, payload):
    from . import agy_quota

    if payload != {"provider": AGY}:
        raise InputError("Choose Antigravity to check quota.")
    if not _REFRESH.acquire(blocking=False):
        return snapshot(store) | {"result": "busy"}
    try:
        # No database transaction or project lock during the external operation.
        result, rows = agy_quota.read_quota()
        success = result in ("ok", "partial")
        with store.tx() as con:
            db = ConversationTransaction(store, con)
            # An account without limits to report must never inherit the old
            # account's readings. Transient errors keep a dated, flagged copy.
            if success or result in ("empty", "unsupported"):
                now = time.time()
                readings = [dict(row, source="cli", checked_at=now) for row in rows] if success else None
                db.set_global("quota:" + AGY, readings)
                db.set_global("quota:agy-partial", True if result == "partial" else None)
            db.set_global("quota:agy-last-check-failed", None if success else True)
        return snapshot(store) | {"result": result}
    finally:
        _REFRESH.release()


def manual(store, payload):
    """Save or clear a local reading when a CLI doesn't report a full balance."""
    provider, group, window = (payload.get(k) for k in ("provider", "group", "window"))
    if (provider not in (CLAUDE, GEMINI) or not isinstance(group, str)
            or (group and not MODEL_NAME.fullmatch(group)) or window not in _WINDOWS):
        raise InputError("Choose a provider, model and quota window.")
    fields = {"provider", "group", "window"}
    key = "quota:" + provider
    with store.tx() as con:
        db = ConversationTransaction(store, con)
        if set(payload) == fields | {"clear"} and payload["clear"] is True:
            # An older note is still removable after a model preference changes.
            kept = [r for r in db.get_global(key, []) if (r["source"], r["group"], r["window"])
                    != ("manual", group, window)]
            db.set_global(key, kept or None)
        else:
            now = time.time()
            pct, reset = payload.get("remaining_pct"), payload.get("resets_at")
            if (set(payload) != fields | {"remaining_pct", "resets_at"}
                    or type(pct) not in (int, float) or not 0 <= pct <= 100
                    or (reset is not None and (type(reset) not in (int, float) or not now < reset < 253402300800))):
                raise InputError("Enter a percentage between 0 and 100 and an optional future reset time.")
            if group and group not in _models(db, provider_by_name(provider)):
                raise InputError("This model changed. Reopen Settings and try again.")
            readings = [(r["group"], r["window"]) for r in db.get_global(key, []) if r["source"] == "manual"]
            if len(readings) >= (2 + len(ROLES_WITH_TASKS)) * len(_WINDOWS) and (group, window) not in readings:
                raise InputError("Clear an old manual reading before adding another.")
            _record(db, provider, [{"group": group, "window": window, "remaining_pct": pct,
                                    "remaining_count": None, "resets_at": reset, "status": "reported"}],
                    now, source="manual")
    return snapshot(store)
