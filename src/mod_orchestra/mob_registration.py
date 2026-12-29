"""Opt-in repair of the old generated EntityType builder, one mob at a time."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from . import build, fabric
from .config import PROFILE
from .design_assets import _replace
from .execution import execution, safe_path
from .geckolib import entity_registration
from .made import _blank_comments
from .spec import Spec, read_spec
from .state import StateError, Store
from .update_drafts import workspace_root

_MANIFEST = ".mod-orchestra/generation-manifest.json"


@dataclass
class _Review:
    root: Path
    relative: str
    original: bytes
    manifest: bytes
    # Map mob ID to the reviewed revision and exact old builder line.
    targets: dict[str, tuple[str, bytes]]


def _review(store: Store, proj: dict, spec: Spec) -> _Review | None:
    pid = proj["id"]
    root = Path(proj["root"])
    if (not spec.mobs or proj["status"] not in build.BUILDABLE_STATUSES or spec.mod_id != pid
            or spec.profile != PROFILE["id"] or root != workspace_root(store, pid)):
        return None
    relative = f"src/main/java/{spec.package.replace('.', '/')}/ModMain.java"
    path = safe_path(root, relative)
    manifest = safe_path(root, _MANIFEST)
    if (not path.is_file() or path.stat().st_size > 1024 * 1024
            or not manifest.is_file() or manifest.stat().st_size > 8 * 1024 * 1024):
        return None
    original = path.read_bytes()
    raw = manifest.read_bytes()
    data = json.loads(raw)
    if (data["profile"] != PROFILE["id"] or relative not in data["files"]
            or fabric.current_hashes(data).get(relative) != hashlib.sha256(original).hexdigest()):
        return None
    lines = _blank_comments(original.decode("utf8")).splitlines()
    revision = Store.digest("mob_registration", {
        "project": pid, "created": proj["created_at"], "root": str(root),
        "spec": proj["spec"], "manifest": hashlib.sha256(raw).hexdigest(),
    })
    targets = {}
    for m in spec.mobs:
        declaration, builder = entity_registration(m)
        legacy = builder.replace(".build(null)", f'.build("{m.identifier}")')
        if lines.count(declaration) != 1 or original.count(legacy.encode()) != 1:
            continue
        index = lines.index(declaration)
        if lines[index + 1:index + 2] == [legacy]:
            targets[m.identifier] = (Store.digest(revision, {"mob": m.identifier}), legacy.encode())
    return _Review(root, relative, original, raw, targets)


def revisions(store: Store, proj: dict, spec: Spec) -> dict[str, str]:
    """The gallery stays available even for an unsafe or incomplete project."""
    try:
        review = _review(store, proj, spec)
        return {mid: info[0] for mid, info in review.targets.items()} if review else {}
    except (OSError, StateError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def repair(store: Store, pid: str, mob: str, *, revision: str, confirmed: bool) -> dict:
    from .dispatch import _reopen_build, _source_changed

    if confirmed is not True:
        raise StateError("Confirm the startup warning fix first.")
    with execution(store, pid, "repair_mob_registration"):
        proj = store.project(pid)
        review = _review(store, proj, read_spec(proj["spec"]))
        if not review or mob not in review.targets or revision != review.targets[mob][0]:
            raise StateError("The mob registration changed. Refresh Mobs before trying again.")
        source = build._source(store, pid, held=True)
        if source["pending"]:
            raise StateError("Finish pending project changes before fixing the startup warning.")
        root, relative = review.root, review.relative
        legacy = review.targets[mob][1]
        updated = review.original.replace(legacy, legacy.replace(f'.build("{mob}")'.encode(), b".build(null)"))
        # Only the exact controller edit can become owned, never a concurrent change
        # that happens to be on disk when the manifest is committed.
        manifest = fabric.revised_manifest(json.loads(review.manifest), run_id=f"mob-registration:{mob}",
                                           actor="user", files={relative: hashlib.sha256(updated).hexdigest()})
        if (safe_path(root, relative).read_bytes() != review.original
                or safe_path(root, _MANIFEST).read_bytes() != review.manifest):
            raise StateError("The project changed. Refresh Mobs before trying again.")
        _replace(root, relative, updated)
        try:
            if (safe_path(root, relative).read_bytes() != updated
                    or safe_path(root, _MANIFEST).read_bytes() != review.manifest):
                raise StateError("The project changed while applying the fix. Refresh Mobs.")
            _replace(root, _MANIFEST, manifest.encode("utf8"))
        except Exception:
            if safe_path(root, relative).read_bytes() == updated:
                _replace(root, relative, review.original)
            raise
        _source_changed(store, pid)
        _reopen_build(store, pid)
        store.add_event(pid, "user", "MOB_REGISTRATION_REPAIRED", {"mob": mob, "file": relative})
        return {"mob": mob, "changed": [relative]}
