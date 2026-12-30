"""Validate a Designer's pixel handoff and publish only the assigned sprite files."""
from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath

from .execution import safe_path
from .model_storage import image_receipt, install_bytes
from .pixelpaint import decode_icon, render
from .skin import encode_png
from .spritecheck import catalogue, check_sprites
from .validation import InputError, project_id

MAX_PNG = 64 * 1024
MAX_ICONS = 256  # Eight columns at 8x, at most 1024 x 4096.
MAX_SHEET = 17 * 1024 * 1024


def sprite_request(store, pid, task_id):
    return next((e["payload"] | {"requested_at": e["created_at"], "requested_event_id": e["id"]}
                 for e in reversed(store.events_of(pid, "SPRITES_REQUESTED"))
                 if e["payload"].get("task") == task_id), {})


def _check_name(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", name)
            or name == "contact_sheet" or PureWindowsPath(name + ".png").is_reserved()):
        raise InputError("Use the requested sprite identifier, never a path or reserved filename.")


def icon_asset(root: Path, pid: str, ident: str, block: bool) -> Path:
    _check_name(ident)
    folder = "block" if block else "item"
    return safe_path(root, f"src/main/resources/assets/{project_id(pid)}/textures/{folder}/{ident}.png")


def _read_png(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_PNG + 1)
    except FileNotFoundError:
        raise InputError(f"{path.name} is missing. Supply a fresh grid.") from None
    if len(raw) > MAX_PNG:
        raise InputError(f"{path.name} exceeds 64 KiB.")
    return raw


def read_icon(path):
    """Read a path resolved by icon_asset. Reject oversized or malformed installed artwork."""
    raw = _read_png(path)
    decode_icon(raw)
    return raw


def encode_grid(name, grid, size):
    """Legacy grids for icons, worn armor and ART use up to 64 arbitrary palette symbols."""
    w, h = size
    if not isinstance(grid, dict) or not re.fullmatch("[a-z][a-z0-9_]{0,79}", name) or not (1 <= w <= 256 and 1 <= h <= 256):
        raise InputError("Invalid texture identity or dimensions.")
    palette, rows = grid.get("palette"), grid.get("rows")
    if not isinstance(palette, dict) or not 1 <= len(palette) <= 64 or not isinstance(rows, list) or len(rows) != h:
        raise InputError(f"{name} requires a palette and {h} rows.")
    colors = {".": bytes(4)}
    for key, value in palette.items():
        if (not isinstance(key, str) or len(key) != 1 or key == "."
                or not isinstance(value, str) or not re.fullmatch("#[a-fA-F0-9]{6}", value)):
            raise InputError("Use single palette keys with #RRGGBB colors. Dot is reserved for transparency.")
        colors[key] = bytes.fromhex(value[1:]) + b"\xff"
    if any(not isinstance(row, str) or len(row) != w or not set(row) <= colors.keys() for row in rows):
        raise InputError(f"{name} needs {w} palette symbols in each row.")
    return encode_png(w, h, b"".join(colors[c] for row in rows for c in row))


def _render(name, entry, dest, armor, block):
    if not isinstance(entry, dict) or "id" in entry:
        raise InputError("Key each texture by the assigned identifier.")
    if not entry.keys() - {"palette", "rows"}:
        return encode_grid(name, entry, (64, 32) if armor else (16, 16))
    if armor:
        raise InputError("Worn armor needs a 64x32 grid with palette and rows.")
    current = read_icon(dest) if entry.get("base") == "current" else None
    edit = dict(entry)
    palette = edit.pop("palette", {})
    return render(edit, palette, current, block)


def _contact_sheet(icons):
    """Nearest-neighbour preview in request order, padded with transparency in the last row."""
    columns = min(8, len(icons))
    width = 128 * columns
    result = bytearray()
    for offset in range(0, len(icons), columns):
        group = icons[offset:offset + columns]
        for y in range(16):
            row = b"".join(icon[i:i+4] * 8 for icon in group for i in range(y * 64, (y + 1) * 64, 4))
            result.extend(row.ljust(width * 4, b"\0") * 8)
    return encode_png(width, len(result) // (width * 4), result)


def sprite_names(spec, identifiers, armor_materials):
    """One set of limits and name checks for scheduling, dispatch and installation."""
    if (not isinstance(identifiers, (list, tuple)) or not isinstance(armor_materials, (list, tuple))
            or not (identifiers or armor_materials)):
        raise InputError("Pick at least one item or armor set")
    if len(identifiers) > MAX_ICONS or 2 * len(armor_materials) > MAX_ICONS:
        raise InputError("Select smaller batches in Features, up to 256 icons and 128 armor sets at once.")
    for name in (*identifiers, *armor_materials):
        _check_name(name)
    armor = {m.identifier for m in spec.materials if m.armor}
    if not armor.issuperset(armor_materials) or not set(identifiers) <= catalogue(spec).keys():
        raise InputError("Use only this mod's icons and armor sets.")
    reserved = {f"{mat}_layer_{n}" for mat in armor for n in (1, 2)}
    if collisions := reserved.intersection(identifiers):
        raise InputError(f"{min(collisions)} is reserved for worn armor. Select the other icons separately.")
    layers = {f"{mat}_layer_{n}" for mat in armor_materials for n in (1, 2)}
    return list(dict.fromkeys([*sorted(layers), *identifiers])), layers


def publish_sprites(root, pid, spec, identifiers, armor_materials, pixels, *, staged_since=None):
    """Check the entire handoff in memory before any tracked write. Legacy PNGs retain partial acceptance."""
    names, layers = sprite_names(spec, identifiers, armor_materials)
    known = catalogue(spec)
    if pixels is not None and (not isinstance(pixels, dict) or not pixels or pixels.keys() != set(names)):
        raise InputError("Return a pixel grid for each requested texture and no others.")
    candidates, icons, rejected, receipts = {}, {}, {}, {}
    folder = Path("models/sprites")
    for name in names:
        _check_name(name)
        worn = name in layers
        block = not worn and known[name]["art_kind"] == "block"
        if worn:
            dest = safe_path(root, f"src/main/resources/assets/{project_id(pid)}/textures/models/armor/{name}.png")
        else:
            dest = icon_asset(root, pid, name, block)
        stage = safe_path(root, folder / f"{name}.png")
        receipts[stage] = image_receipt(root, stage, MAX_PNG)
        receipts[dest] = image_receipt(root, dest, MAX_PNG)
        try:
            if pixels is None and staged_since is not None and stage.is_file():
                cutoff = staged_since.get(name) if isinstance(staged_since, dict) else staged_since
                if cutoff is None:
                    raise InputError("unassigned staged PNG")
                newest = max(cutoff, dest.stat().st_mtime if dest.exists() else 0)
                if stage.stat().st_mtime < newest:
                    raise InputError("staged PNG predates this assignment or a newer texture")
            raw = _read_png(stage) if pixels is None else _render(name, pixels[name], dest, worn, block)
            rgba = decode_icon(raw, size=(64, 32) if worn else (16, 16))
            alpha = rgba[3::4]
            if block and min(alpha) < 255:
                raise InputError("blocks need opaque pixels")
            if not block and len(set(alpha)) == 1:
                raise InputError("armor layers need transparent areas" if worn else "items need a transparent background")
        except InputError as exc:
            rejected[name] = str(exc)
            continue
        candidates[name] = (stage, dest, raw)
        if not worn:
            icons[name] = rgba
    rejected.update(check_sprites(spec, {name: candidates[name][2] for name in icons}))
    if (pixels is not None and rejected) or len(rejected) == len(names):
        detail = "; ".join(f"{name}: {error}" for name, error in rejected.items())
        reason = "sprite batch rejected" if pixels is not None else "no sprite passed validation"
        raise InputError(f"{reason}: {detail}")

    approved = [rgba for name, rgba in icons.items() if name not in rejected]
    sheet = None
    if approved:
        sheet = safe_path(root, folder / "contact_sheet.png")
        original_sheet = image_receipt(root, sheet, MAX_SHEET)
        preview = _contact_sheet(approved)
    installed = []
    for name, (stage, dest, raw) in candidates.items():
        if name in rejected:
            continue
        if image_receipt(root, stage, MAX_PNG) != receipts[stage]:
            raise InputError(f"{name} changed in staging. Review this sprite again.")
        if pixels is not None:
            stage.parent.mkdir(parents=True, exist_ok=True)
            install_bytes(stage, raw)
        if image_receipt(root, dest, MAX_PNG) != receipts[dest]:
            raise InputError(f"{name} changed during editing. Review this sprite again.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        install_bytes(dest, raw)
        installed.append(dest.relative_to(root).as_posix())
    if sheet is not None:
        if image_receipt(root, sheet, MAX_SHEET) != original_sheet:
            raise InputError("The sprite preview changed during editing.")
        install_bytes(sheet, preview)
    return installed, rejected, sheet
