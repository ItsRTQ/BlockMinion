"""Stage Designer-authored pixel grids for the active SPRITES run. Installation stays in dispatch."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path, PureWindowsPath

from .skin import decode_png
from .spec import read_spec
from .spritecheck import catalogue, check_sprites
from .state import StateError, Store
from .textures import png_from_pixels
from .validation import InputError, safe_inside

MAX_BATCH = 64
MAX_SET = 256  # cap preview dimensions at 1024 x 4096
TOOL = {
    "name": "orchestra_paint_sprites",
    "description": "Stage original 16x16 icons and an 8x contact sheet. One shared palette maps single letters/digits to #RRGGBB. Use . for transparent pixels. Submit only requested ids. No installation.",
    "inputSchema": {
        "type": "object", "required": ["palette", "sprites"], "additionalProperties": False,
        "properties": {
            "palette": {"type": "object", "additionalProperties": {"type": "string"}},
            "sprites": {"type": "array", "minItems": 1, "maxItems": MAX_BATCH, "items": {
                "type": "object", "required": ["id", "rows"], "additionalProperties": False,
                "properties": {"id": {"type": "string"}, "rows": {"type": "array", "minItems": 16, "maxItems": 16,
                                                               "items": {"type": "string", "minLength": 16, "maxLength": 16}}},
            }},
        },
    },
}


def _pixels(ident, rows, colours, block):
    if not isinstance(rows, list) or len(rows) != 16:
        raise InputError(f"{ident}: supply 16 rows from top to bottom")
    pixels = []
    for y, row in enumerate(rows, 1):
        if not isinstance(row, str) or len(row) != 16:
            raise InputError(f"{ident} row {y}: expected 16 characters")
        for x, ch in enumerate(row, 1):
            if ch not in colours:
                raise InputError(f"{ident} row {y} column {x}: add {ch!r} to palette or correct the pixel")
        pixels.append([colours[ch] for ch in row])
    if block and any("." in row for row in rows):
        raise InputError(f"{ident}: fill all block pixels with opaque colours")
    if not block and not any("." in row for row in rows):
        raise InputError(f"{ident}: use . for the transparent background")
    return pixels


def _sheet(grids):
    cols = min(8, len(grids))
    lines = []
    for offset in range(0, len(grids), cols):
        group = grids[offset:offset + cols]
        for y in range(16):
            row = [px for grid in group for px in grid[y] for _ in range(8)]
            row.extend([(0, 0, 0, 0)] * (128 * cols - len(row)))
            lines.extend([row] * 8)
    return png_from_pixels(128 * cols, len(lines), lines)


def _check_path(path, *, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
        raise InputError(f"Unsafe sprite path: {path.name}. Use ordinary directories and unlinked files.")


def sprite_request(store, pid, task):
    return next((e["payload"] for e in reversed(store.events_of(pid, "SPRITES_REQUESTED"))
                 if e["payload"].get("task") == task), {})


def _sprite_folder(root):
    folder = root / "models" / "sprites"
    for directory in (root, root / "models", folder):
        _check_path(directory, directory=True)
    safe_inside(root, "models/sprites")
    return folder


def _stage(folder, files):
    for name in files:
        _check_path(folder / name)
    folder.mkdir(parents=True, exist_ok=True)
    # Validate the entire batch before creating any output. Replace files without following links.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        for name, data in files.items():
            (Path(tmp) / name).write_bytes(data)
        # Bounded copies work on filesystems without hard links. A maximum-size
        # 1024 x 4096 RGBA sheet needs 16 MiB plus PNG and compression overhead.
        # Only roll back successful replacements, never the locked/failed destination.
        backups = {}
        for name in files:
            if (folder / name).exists():
                backups[name] = Path(tmp) / (name + ".old")
                limit = 17 * 1024 * 1024 if name == "contact_sheet.png" else 64 * 1024
                with (folder / name).open("rb") as src:
                    original = src.read(limit + 1)
                if len(original) > limit:
                    raise InputError(f"{name} exceeds the safe backup limit of {limit} bytes. Nothing staged.")
                backups[name].write_bytes(original)
        published = []
        try:
            for name in files:
                os.replace(Path(tmp) / name, folder / name)
                published.append(name)
        except OSError:
            for name in reversed(published):
                if name in backups:
                    os.replace(backups[name], folder / name)
                else:
                    (folder / name).unlink()
            raise


def _submitted(con, pid, run, folder, allowed, files):
    """Recover only icons previously encoded by this operation during this run."""
    rows = con.execute("SELECT payload_json FROM events WHERE project_id=? AND kind='SPRITES_STAGED' "
                       "AND actor='controller' ORDER BY id DESC", (pid,))
    last = next((data for row in rows if (data := json.loads(row[0]))["run"] == run), {})
    digests = dict(last.get("icons", []))
    digests.update((ident, hashlib.sha256(raw).hexdigest()) for ident, raw in files.items())
    if len(digests) > MAX_SET:
        raise InputError(f"Limit this SPRITES run to {MAX_SET} distinct icons")
    batch = {}
    for ident, digest in digests.items():
        if ident not in allowed or not re.fullmatch("[a-z][a-z0-9_]{0,63}", ident):
            raise StateError("Unexpected previously submitted icon")
        if ident in files:
            batch[ident] = files[ident]
            continue
        path = folder / f"{ident}.png"
        _check_path(path)
        with path.open("rb") as src:
            raw = src.read(2048)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise InputError(f"{ident} changed after staging. Resubmit its grid.")
        batch[ident] = raw
    return batch, list(digests.items())


def _grid(raw):
    _, _, rgba = decode_png(raw)
    return [[tuple(rgba[i:i+4]) for i in range(y, y+64, 4)] for y in range(0, 1024, 64)]


def paint(store: Store, scope: tuple, palette, sprites):
    pid, task, run, version = scope
    if not re.fullmatch(re.escape(pid) + r":SPRITES:\d+", task):
        raise StateError("Expected a SPRITES task")
    if not isinstance(palette, dict) or not 4 <= len(palette) <= 62:
        raise InputError("Supply 4–62 single-letter or digit palette entries, each mapped to #RRGGBB")
    colours = {".": (0, 0, 0, 0)}
    for ch, value in palette.items():
        if not isinstance(ch, str) or not re.fullmatch("[a-zA-Z0-9]", ch):
            raise InputError("Use one letter or digit per palette key. Dot is reserved for transparency.")
        if not isinstance(value, str) or not re.fullmatch("#[0-9a-fA-F]{6}", value):
            raise InputError(f"Palette {ch}: use #RRGGBB")
        colours[ch] = (*bytes.fromhex(value[1:]), 255)
    if not isinstance(sprites, list) or not 1 <= len(sprites) <= MAX_BATCH:
        raise InputError(f"Supply 1–{MAX_BATCH} sprites per call")
    project = store.project(pid)
    spec = read_spec(project["spec"])
    known = catalogue(spec)
    allowed = set(sprite_request(store, pid, task).get("items", [])).intersection(known)
    files = {}
    for entry in sprites:
        if not isinstance(entry, dict) or set(entry) != {"id", "rows"}:
            raise InputError("Each sprite needs only id and rows")
        ident = entry["id"]
        if (not isinstance(ident, str) or not re.fullmatch("[a-z][a-z0-9_]{0,63}", ident)
                or ident not in allowed or ident == "contact_sheet" or ident.endswith(("_layer_1", "_layer_2"))
                or PureWindowsPath(ident + ".png").is_reserved()):
            raise InputError("Use a requested, non-reserved icon id, never a path or armor layer")
        if ident in files:
            raise InputError(f"{ident}: submit each id once")
        grid = _pixels(ident, entry["rows"], colours, known[ident]["art_kind"] == "block")
        files[ident] = png_from_pixels(16, 16, grid)
    # Hold the controller's transaction through publication so release/reclaim cannot race the check.
    with store.tx() as con:
        active = con.execute("""
            SELECT 1 FROM tasks t JOIN runs r ON r.task_id=t.id AND r.project_id=t.project_id
            JOIN projects p ON p.id=t.project_id
            WHERE p.id=? AND p.root=? AND p.spec_state='APPROVED' AND t.id=? AND t.role='designer'
              AND t.version=? AND t.lease_owner='agent:designer' AND t.state IN ('LEASED','RUNNING')
              AND t.lease_expiry>? AND r.id=? AND r.role='designer' AND r.state='RUNNING'
        """, (pid, project["root"], task, version, time.time(), run)).fetchone()
        if not active:
            raise StateError("No active approved Designer lease for this SPRITES run")
        folder = _sprite_folder(Path(project["root"]))
        batch, icons = _submitted(con, pid, run, folder, allowed, files)
        rejected = check_sprites(spec, batch)
        if rejected:
            raise InputError("Nothing staged. " + "; ".join(f"{k}: {v}" for k, v in rejected.items()))
        outputs = {f"{ident}.png": data for ident, data in files.items()}
        outputs["contact_sheet.png"] = _sheet([_grid(raw) for raw in batch.values()])
        store.event(con, pid, "controller", "SPRITES_STAGED", {"run": run, "icons": icons})
        _stage(folder, outputs)
    return {"checked": list(batch), "changed_files": [f"models/sprites/{name}" for name in outputs],
            "preview": "models/sprites/contact_sheet.png", "columns": min(8, len(batch)), "scale": 8}
