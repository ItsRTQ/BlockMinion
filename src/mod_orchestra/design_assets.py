"""File boundary for text-only designers. Only the controller chooses paths.

The local MCP edits a private candidate. Check the complete set, including the
preview the designer reviewed, before handing it to the regular installers.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import zlib
from pathlib import Path

from . import armor3d, blocks3d, model3d, models
from .execution import files_under, safe_path
from .provider import design_target, design_task
from .state import StateError
from .validation import InputError

_FOLDER = {"mob": models.MODEL_DIR, "armor": models.MODEL_DIR, "item": model3d.DIR,
           "block": blocks3d.BDIR, "projectile": model3d.PDIR}
_PART = {"mob": "entity", "item": "item/model3d", "block": "block/model3d",
         "armor": "item/armor", "projectile": "item/model3d/projectile"}
_EXPORTS = (".bbmodel", ".geo.json", ".animation.json", ".png")
_OUTPUTS = (*_EXPORTS, "_render.png")
_MAX_FILE = 4 * 1024 * 1024


def _assignment(envelope):
    if not design_task(envelope.project_id, envelope.task_id, envelope.role):
        raise StateError("The selected task is not an assigned model.")
    kind = envelope.task_id.split(":")[1]
    target, ident = design_target(envelope.task_id)
    stem = ident + "_armor" if target == "armor" else ident
    return {"kind": kind, "target": target, "id": ident, "stem": stem, "folder": _FOLDER[target]}


def _read(path):
    if not path.is_file() or not 0 < path.stat().st_size <= _MAX_FILE:
        raise StateError(f"Missing or oversized design file: {path.name}")
    with path.open("rb") as f:
        data = f.read(_MAX_FILE + 1)
    if len(data) > _MAX_FILE:
        raise StateError("Design file exceeds the size limit.")
    return data


def _png(data):
    """Bound the inflated image before handing it to the existing PNG reader."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise StateError("Missing PNG header.")
    width, height = (int.from_bytes(data[i:i+4], "big") for i in (16, 20))
    if not (1 <= width <= 2048 and 1 <= height <= 2048 and width * height <= 2_097_152):
        raise StateError("Unsupported image dimensions.")
    pos, decoder, remaining = 8, zlib.decompressobj(), (width * 4 + 1) * height + 1
    while pos < len(data):
        size = int.from_bytes(data[pos:pos+4], "big")
        end = pos + 12 + size
        chunk = data[pos+4:end-4]
        if end > len(data) or zlib.crc32(chunk) != int.from_bytes(data[end-4:end], "big"):
            raise StateError("Invalid PNG checksum.")
        if chunk[:4] == b"IDAT":
            remaining -= len(decoder.decompress(chunk[4:], remaining))
            if remaining <= 0 or decoder.unused_data:
                raise StateError("Oversized PNG payload.")
        if chunk[:4] == b"IEND" and decoder.eof and end == len(data):
            return
        pos = end
    raise StateError("Incomplete PNG data.")


def _read_set(workspace, info):
    root = safe_path(workspace, info["folder"])
    result = {}
    for ext in _OUTPUTS:
        path = safe_path(root, info["stem"] + ext)
        result[ext] = _read(path) if path.exists() else None
    return result


def _skin_digest(original):
    if not all(original.get(ext) for ext in _EXPORTS):
        raise StateError("The original model or its exports are missing.")
    return hashlib.sha256(b"".join(hashlib.sha256(original[ext]).digest() for ext in _EXPORTS)).hexdigest()


def skin_revision(workspace: Path, ident: str) -> str:
    """Bind a review to one complete mob model, including its source pixels."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", ident):
        raise StateError("Invalid model identifier.")
    original = _read_set(workspace, {"folder": models.MODEL_DIR, "stem": ident})
    digest = _skin_digest(original)
    try:
        _png(original[".png"])
        model = json.loads(original[".bbmodel"])
        if (not isinstance(model, dict) or model.get("model_identifier") != ident or
                not model.get("elements") or len(model.get("textures", [])) > 1):
            raise StateError("A single existing model and texture are required.")
        for ext in (".geo.json", ".animation.json"):
            if not isinstance(json.loads(original[ext]), dict):
                raise StateError("Invalid model export.")
    except (ValueError, TypeError, zlib.error, RecursionError) as exc:
        raise StateError("The existing model or texture could not be verified.") from exc
    return digest


def _check_repaint(old_png, new_png):
    from .skin import decode_png
    before, after = decode_png(old_png), decode_png(new_png)
    if before[:2] != after[:2] or before[2][3::4] != after[2][3::4]:
        raise StateError("Preserve texture dimensions and opacity.")
    if before[2] == after[2]:
        raise StateError("The proposed texture did not change any pixels.")
    if any(before[2][i:i+3] != after[2][i:i+3] for i in range(0, len(before[2]), 4) if not before[2][i+3]):
        raise StateError("Leave fully transparent pixels unchanged.")


def _skin_structure(data):
    # The MCP embeds the PNG and binds faces to its texture UUID. Everything
    # else in the original project, including face UVs and bone IDs, must match.
    model = json.loads(data)
    model.pop("textures", None)
    for element in model["elements"]:
        for face in element.get("faces", {}).values():
            face.pop("texture", None)
    return model


def _check_installer_paths(workspace, info):
    # The existing installer writes into src, plus history and the manifest.
    # Do not let a link in those destinations redirect its writes.
    for _ in files_under(workspace, "src"):
        pass
    safe_path(workspace, ".mod-orchestra/generation-manifest.json")
    safe_path(workspace, ".mod-orchestra/previews")
    folder = safe_path(workspace, info["folder"])
    for path in folder.glob(info["stem"] + "_*.png"):
        safe_path(workspace, path.relative_to(workspace))
    if info["target"] == "item":
        for tag in ("hand", "firstperson"):
            safe_path(folder, f"{info['stem']}_{tag}_preview.bbmodel")


def _replace(root, relative, data):
    dest = safe_path(root, relative)
    if data is None:
        dest.unlink(missing_ok=True)
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    safe_path(root, relative)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, safe_path(root, relative))
    finally:
        temp.unlink(missing_ok=True)


def _local_original(path):
    """A manual import can repair empty or damaged files. No bytes go to a provider."""
    if not path.exists():
        return None
    limit = 16 * 1024 * 1024
    with path.open("rb") as f:
        original = f.read(limit + 1)
    if len(original) > limit:
        raise StateError(f"Cannot safely back up {path.name} for this import (over 16 MiB).")
    return original


class _Delivery:
    """Keep the current model and its installed exports intact on a rejected delivery."""
    def __init__(self, workspace, project_id, info, run_id, *, local_import=False):
        self.ws = workspace
        self.info = info
        _check_installer_paths(self.ws, info)
        self.local_import = local_import
        if local_import:
            source = safe_path(self.ws, info["folder"])
            self.original = {ext: _local_original(safe_path(source, info["stem"] + ext)) for ext in _EXPORTS}
        else:
            self.original = _read_set(self.ws, info)
        self.installed = {}
        self.written = {}
        self.history = None
        if run_id:
            self.history = Path(".mod-orchestra/previews") / models._safe_dirname(run_id)
            if safe_path(self.ws, self.history).exists():
                raise StateError("Preview history already exists for this run.")
        for folder, ext in (("geo", ".geo.json"), ("animations", ".animation.json"), ("textures", ".png")):
            rel = Path("src/main/resources/assets") / project_id / folder / _PART[info["target"]] / (info["id"] + ext)
            self._track(rel)
        self._track(Path(".mod-orchestra/generation-manifest.json"))

    def promote(self, assets):
        files = []
        try:
            for ext, data in assets.items():
                rel = Path(self.info["folder"]) / (self.info["stem"] + ext)
                _replace(self.ws, rel, data)
                self.written[ext] = data
                files.append(rel.as_posix())
        except BaseException:
            self.rollback()
            raise
        return files

    def _track(self, rel):
        path = safe_path(self.ws, rel)
        self.installed[rel] = _local_original(path) if self.local_import else (_read(path) if path.exists() else None)

    def _track_wiring(self, envelope):
        # These are the controller's own destinations. No source or project
        # configuration is copied to the MCP or passed to the designer.
        from .validation import PACKAGE
        target, ident = self.info["target"], self.info["id"]
        assets = Path("src/main/resources/assets") / envelope.project_id
        for rel in (Path("build.gradle"), Path("gradle.properties"), assets / "model3d/index.json"):
            self._track(rel)
        if target != "projectile":
            self._track(Path("src/main/resources/fabric.mod.json"))
        if target == "item":
            self._track(assets / "models/item" / (ident + ".json"))
            self._track(Path(".mod-orchestra/items3d") / (ident + ".icon-model.json"))
            for tag in ("hand", "firstperson"):
                for ext in ("png", "bbmodel"):
                    self._track(Path(self.info["folder"]) / f"{ident}_{tag}_preview.{ext}")
        package = (envelope.design_request or {}).get("package")
        if not package:
            return  # Isolated bridge tests do not install into a generated workspace.
        if not PACKAGE.fullmatch(package):
            raise StateError("Invalid Java package in the approved project.")
        directory = Path("src/main/java") / package.replace(".", "/")
        names = set(model3d.support_java(package))
        if target == "block":
            names.update(blocks3d.support_java(package))
            names.add("ModMain.java")
        for name in names:
            self._track(directory / name)

    def rollback(self):
        if not self.written:
            return
        for ext, written in self.written.items():
            rel = Path(self.info["folder"]) / (self.info["stem"] + ext)
            path = safe_path(self.ws, rel)
            if path.is_file() and path.stat().st_size == len(written) and path.read_bytes() == written:
                _replace(self.ws, rel, self.original[ext])
        for rel, previous in self.installed.items():
            path = safe_path(self.ws, rel)
            if (not path.is_file() and previous is not None) or (path.is_file() and
                    (previous is None or path.stat().st_size != len(previous) or path.read_bytes() != previous)):
                _replace(self.ws, rel, previous)
        # The archive writer rolls back only files it created, never an entire history directory.
        self.written.clear()


def snapshot_delivery(envelope, *, run_id=None):
    info = _assignment(envelope)
    delivery = _Delivery(envelope.workspace, envelope.project_id, info, run_id)
    if info["target"] in ("item", "projectile", "block"):
        delivery._track_wiring(envelope)
    envelope._delivery = delivery
    return delivery.rollback


def import_delivery(workspace, pid, mob, run_id, assets):
    info = {"target": "mob", "id": mob, "stem": mob, "folder": models.MODEL_DIR}
    delivery = _Delivery(workspace, pid, info, run_id, local_import=True)
    delivery.promote(assets)
    return delivery.rollback


def prepare_assets(envelope, temporary_root: Path) -> dict:
    from . import rigs
    info = _assignment(envelope)
    kind, ident, stem = info["kind"], info["id"], info["stem"]
    request = envelope.design_request or {}
    if not hasattr(envelope, "_delivery"):
        snapshot_delivery(envelope)
    previous = envelope._delivery.original
    info.update(original=bool(previous[".bbmodel"]), scaffold=False, edit=bool(request.get("edit")),
                scope=request.get("scope", "all"), selective=bool(request.get("skin_revision")),
                required_clips=[], allowed_clips=[], remove=[])
    if kind == "ANIMATE":
        if any(a.get("player") for a in request.get("anims", [])):
            raise StateError("A player animation requires a separate rig.")
        info.update(required_clips=[a["name"] for a in request["anims"]], remove=list(request.get("remove", [])))
        info["allowed_clips"] = info["required_clips"] + info["remove"]
    if kind == "MODEL":
        mob = request["mob"]
        if info["scope"] != "skin":
            info["required_clips"] = [c.split(".")[-1] for c in models.required_clips(ident, mob.get("behavior", "passive"))]
        info["needs_held_item"] = bool(request.get("needs_held_item"))
    if kind == "ARMOR3D":
        info["required_clips"] = ["idle"]
    if (info["edit"] or kind == "ANIMATE" or info["scope"] == "skin") and not all(previous[k] for k in _EXPORTS):
        raise StateError("The original model or its exports are missing.")
    if info["scope"] == "skin":
        if kind != "MODEL":
            raise StateError("Skin-only work requires an existing mob model.")
        if request.get("skin_revision") and request["skin_revision"] != _skin_digest(previous):
            raise StateError("The original model changed. Review the texture request again.")
        if info["edit"] or len(json.loads(previous[".bbmodel"]).get("textures", [])) > 1:
            raise StateError("Resolve the existing edit or multiple textures before recoloring.")
        for path, data in envelope._delivery.installed.items():
            if path.name == stem + ".png" and data != previous[".png"]:
                raise StateError("The installed texture differs from the model. Review it before recoloring.")
    if info["edit"] or kind == "ANIMATE":
        _snapshot(envelope, info)
    for ext in _EXPORTS:
        data = previous[ext]
        if data is None:
            continue
        if ext == ".png":
            _png(data)
        else:
            json.loads(data)
        safe_path(temporary_root, stem + ext).write_bytes(data)
    source = safe_path(temporary_root, stem + ".bbmodel")
    if kind == "MODEL" and not info["original"]:
        plan = request["mob"].get("body_plan") or rigs.DEFAULT_BODY_PLAN
        if plan not in rigs.BODY_PLANS:
            raise StateError("Invalid scaffold.")
        base = rigs.rig_bbmodel_for(plan, ident, envelope.project_id)
        source.write_text(json.dumps(base), encoding="utf8")
        info["scaffold"] = True
    if kind == "ARMOR3D":
        template = (armor3d.TEMPLATE_DIR / "armor_template.bbmodel").read_bytes()
        if not info["original"] or previous[".bbmodel"] == template:
            base = json.loads(template)
            base.update(name=stem, model_identifier=stem, mod_id=envelope.project_id, model_type="Armor")
            source.write_text(json.dumps(base), encoding="utf8")
            info["scaffold"] = True
    return info


def _snapshot(envelope, info):
    from .modeledit import EDIT_DIR
    req = envelope.design_request
    if info["kind"] == "ANIMATE":
        base = Path(".mod-orchestra/animate") / info["target"] / info["id"]
        rel = Path(req["snapshot"])
    else:
        base = Path(EDIT_DIR) / info["id"]
        rel = Path(req["snapshot"]).relative_to(envelope.workspace)
    if rel.parent != base or not re.fullmatch(r"\d{8}-\d{6}(?:-[0-9a-f]{4})?|[0-9a-f]{24}", rel.name):
        raise StateError("Invalid design checkpoint.")
    snap = safe_path(envelope.workspace, rel)
    for ext in (".geo.json", ".png", ".animation.json"):
        data = _read(safe_path(snap, "before" + ext))
        if ext == ".png":
            _png(data)
        if data != envelope._delivery.original[ext]:
            raise StateError("The model changed after this request. Review the current model and request the change again.")
    return snap


def _validate_animation(envelope, root, info):
    from .animate import shape_changes
    req, stem = envelope.design_request, info["stem"]
    snap = _snapshot(envelope, info)
    def load(folder, name):
        return json.loads((folder / name).read_bytes())
    problems = shape_changes(load(snap, "before.geo.json"), load(root, stem + ".geo.json"),
                             (snap / "before.png").read_bytes(), (root / (stem + ".png")).read_bytes())
    old = load(snap, "before.animation.json")["animations"]
    clips = load(root, stem + ".animation.json")["animations"]
    prefix = f"animation.{stem}."
    editable = {prefix + name for name in info["allowed_clips"]}
    for name in set(clips) | set(old):
        if name not in editable and old.get(name) != clips.get(name):
            problems.append("Unrequested clip changed: " + name)
    for a in req["anims"]:
        clip = clips.get(prefix + a["name"], {})
        if not clip.get("bones") or (clip.get("loop") is True) != a["loop"]:
            problems.append("Missing keys or incorrect loop for " + a["name"])
    if any(prefix + name in clips for name in info["remove"]):
        problems.append("Requested clip is still present.")
    if problems:
        raise StateError("; ".join(problems[:5]))


def validate_assets(envelope, temporary_root, info):
    from .modeledit import check_edit
    if not all(info.get(k) == v for k, v in _assignment(envelope).items()):
        raise StateError("The candidate belongs to another design.")
    req, stem = envelope.design_request, info["stem"]
    assets = {ext: _read(safe_path(temporary_root, stem + ext)) for ext in _OUTPUTS}
    try:
        for ext in (".png", "_render.png"):
            _png(assets[ext])
        model = json.loads(assets[".bbmodel"])
        if not model.get("elements") or model.get("model_identifier") != stem:
            raise StateError("The Blockbench model is empty or has a different identifier.")
        if any(t.get("path") or t.get("relative_path") or (t.get("source") and
               not t["source"].startswith("data:image/png;base64,")) for t in model.get("textures", [])):
            raise StateError("Only embedded textures are allowed.")
        with tempfile.TemporaryDirectory(dir=temporary_root) as checked:
            # Validators share the same layout as the installer, isolated from older exports.
            workspace = Path(checked)
            folder = workspace / info["folder"]
            folder.mkdir(parents=True)
            for ext, data in assets.items():
                (folder / (stem + ext)).write_bytes(data)
            target = info["target"]
            if target == "mob":
                result = models.validate_model_files(workspace, stem, req.get("mob", {}).get("behavior", "passive"),
                                                     needs_held_item=bool(req.get("needs_held_item")),
                                                     texture_only=info["scope"] == "skin")
            elif target == "armor":
                result = armor3d.validate_armor3d_files(workspace, info["id"], tuple(req["pieces"]))
            else:
                bounds = {"item": model3d.ITEM_BOUNDS, "block": blocks3d.BOUNDS, "projectile": model3d.PROJ_BOUNDS}
                result = model3d.validate_item3d(workspace, stem, folder=info["folder"], bounds=bounds[target])
            if not result["cubes"]:
                raise StateError("The exported geometry is empty.")
        if info["kind"] == "ANIMATE":
            _validate_animation(envelope, temporary_root, info)
        elif info["edit"]:
            verdict = check_edit(_snapshot(envelope, info), temporary_root, stem, req.get("may_change"))
            if verdict["violations"]:
                raise StateError("; ".join(verdict["violations"][:4]))
        if info["scope"] == "skin":
            original = envelope._delivery.original
            if _skin_structure(original[".bbmodel"]) != _skin_structure(assets[".bbmodel"]):
                raise StateError("A texture edit cannot change the model, bone names, UVs or clips.")
            _check_repaint(original[".png"], assets[".png"])
            for ext in (".geo.json", ".animation.json"):
                if json.loads(envelope._delivery.original[ext]) != json.loads(assets[ext]):
                    raise StateError("A skin-only request cannot change geometry or animations.")
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, zlib.error, InputError) as exc:
        raise StateError(f"Invalid design assets: {str(exc)[:350]}") from None
    return assets


def promote_assets(envelope, temporary_root, info):
    assets = validate_assets(envelope, temporary_root, info)
    delivery = envelope._delivery
    _check_installer_paths(delivery.ws, info)
    if delivery.history and safe_path(delivery.ws, delivery.history).exists():
        raise StateError("This run's preview destination is no longer empty.")
    if _read_set(delivery.ws, info) != delivery.original:
        raise StateError("The original model changed. Review it before retrying.")
    for rel, expected in delivery.installed.items():
        path = safe_path(delivery.ws, rel)
        if (_read(path) if path.is_file() else None) != expected:
            raise StateError("The installed model changed during the request.")
    if info["scope"] == "skin":
        # Re-exported and compared above. Preserve the exact original files.
        for ext in (".geo.json", ".animation.json"):
            del assets[ext]
    return delivery.promote(assets)
