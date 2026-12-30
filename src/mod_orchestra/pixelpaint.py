"""Pure 16×16 sprite operations. A private PNG chunk travels with the accepted pixels."""
from __future__ import annotations

import json
import re
import string
import struct
import zlib

from .skin import decode_png, encode_png
from .validation import InputError

_KEYS = string.ascii_letters + string.digits
_NAME = "^[A-Za-z][a-zA-Z0-9_]{0,31}$"
_POINTS = {"pixel": (1, 1), "line": (2, 2), "curve": (3, 3), "polygon": (3, 32),
           "fill": (1, 1), "patch": (1, 1)}


def validate_palette(palette, *, imported=False):
    if not isinstance(palette, dict) or len(palette) > 62:
        raise InputError("Supply at most 62 single-letter or digit palette entries mapped to #RRGGBB")
    for key, value in palette.items():
        if not isinstance(key, str) or len(key) != 1 or key not in _KEYS:
            raise InputError("Use one letter or digit per palette key. Dot is reserved for transparency.")
        pattern = "#[a-fA-F0-9]{6}" + ("([a-fA-F0-9]{2})?" if imported else "")
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise InputError(f"Palette {key}: use #RRGGBB")


def _rows(rows, palette, *, patch=False):
    if not isinstance(rows, list) or not (1 <= len(rows) <= 16 if patch else len(rows) == 16):
        raise InputError("supply 1–16 patch rows" if patch else "supply 16 rows from top to bottom")
    width = None if patch else 16
    for y, row in enumerate(rows, 1):
        if not isinstance(row, str) or not 1 <= len(row) <= 16 or (width and len(row) != width):
            raise InputError(f"row {y}: expected {width or '1–16'} characters")
        width = len(row)
        for x, key in enumerate(row, 1):
            if key not in palette and key != "." and not (patch and key == "~"):
                raise InputError(f"row {y} column {x}: add {key!r} to palette or correct the pixel")
    return [list(row) for row in rows]


def _merge(layers, changes, palette, *, stored=False):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 8:
        raise InputError("supply 1–8 layers")
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or change.keys() - {"name", "rows"}:
            raise InputError("each layer takes name and optional rows")
        name = change.get("name")
        if not isinstance(name, str) or not re.fullmatch(_NAME, name) or name in seen:
            raise InputError("use unique layer names: letter first, then letters, digits or _, max 32")
        seen.add(name)
        if "rows" in change or stored:
            layers[name] = _rows(change.get("rows"), palette)
        elif name not in layers:
            layers[name] = [list("." * 16) for _ in range(16)]
    if len(layers) > 8:
        raise InputError("limit the resulting sprite to 8 layers")


def _document(palette, layers):
    return {"palette": palette, "layers": [{"name": name, "rows": ["".join(row) for row in grid]}
                                          for name, grid in layers.items()]}


def _compose(palette, layers):
    colors = {k: bytes.fromhex(v[1:] + ("ff" if len(v) == 7 else "")) for k, v in palette.items()}
    pixels = [bytes(4)] * 256
    for grid in layers.values():
        for y, row in enumerate(grid):
            for x, key in enumerate(row):
                if key != ".":
                    pixels[16*y+x] = colors[key]
    return b"".join(pixels)


def _decode(raw, dimensions):
    # Preflight one bounded stream before passing the exact same IDAT to the shared decoder.
    if not isinstance(raw, bytes) or len(raw) > 65536 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("expected a PNG up to 64 KiB")
    pos, compressed, documents = 8, bytearray(), []
    while pos + 12 <= len(raw):
        size, kind = struct.unpack_from(">I4s", raw, pos)
        end = pos + 8 + size
        if end + 4 > len(raw):
            raise ValueError("truncated PNG chunk")
        valid = zlib.crc32(raw[pos+4:end]) == struct.unpack_from(">I", raw, end)[0]
        data = raw[pos+8:end]
        if not valid and kind != b"bmEd":
            raise ValueError("bad PNG checksum")
        if pos == 8:
            if kind != b"IHDR" or size != 13 or data[8] != 8 or any(data[10:]):
                raise ValueError("expected a non-interlaced 8-bit PNG")
            width, height = struct.unpack(">II", data[:8])
            if dimensions not in ((16, 16), (64, 32)):
                raise ValueError("unsupported sprite size")
            if (width, height) != dimensions:
                raise ValueError(f"{width}x{height}, need {dimensions[0]}x{dimensions[1]}")
        elif kind == b"IDAT":
            compressed.extend(data)
        elif kind == b"bmEd":
            documents.append(data if valid else None)
        elif kind == b"IEND" and not size and end + 4 == len(raw):
            break
        elif kind == b"tRNS":
            # The shared creative gates decode alpha channels but ignore this chunk.
            raise ValueError("convert tRNS transparency to an RGBA channel")
        elif kind == b"acTL" or (not kind[0] & 32 and kind != b"PLTE"):
            raise ValueError("unsupported PNG chunk; use ordinary RGBA")
        pos = end + 4
    else:
        raise ValueError("missing PNG end")
    stream = zlib.decompressobj()
    limit = (width * 4 + 1) * height  # At most RGBA plus one filter byte per row.
    if len(stream.decompress(compressed, limit + 1)) > limit or not stream.eof or stream.unused_data:
        raise ValueError("invalid or oversized PNG data")
    return decode_png(raw)[2], documents[0] if len(documents) == 1 else None


def _checked_png(raw, size=(16, 16)):
    try:
        return _decode(raw, size)
    except (ValueError, zlib.error, struct.error) as exc:
        raise InputError(f"Cannot load sprite ({exc}); use fresh or repair the PNG") from exc


def decode_icon(raw: bytes, *, size=(16, 16)) -> bytes:
    """Bounded RGBA decode for final validation, independent of editable palette limits."""
    return _checked_png(raw, size)[0]


def inspect_sprite(raw: bytes) -> dict:
    """Recover validated editable data or flatten the visible PNG without quantization."""
    pixels, stored = _checked_png(raw)
    if stored and len(stored) <= 8192:
        try:
            doc = json.loads(stored.decode("ascii"))
            if (isinstance(doc, dict) and doc.keys() == {"version", "palette", "layers"}
                    and type(doc["version"]) is int and doc["version"] == 1):
                palette, layers = doc["palette"], {}
                validate_palette(palette, imported=True)
                _merge(layers, doc.get("layers"), palette, stored=True)
                if _compose(palette, layers) == pixels:
                    return {"source": "embedded", **_document(palette, layers)}
        except (ValueError, RecursionError, InputError):
            pass  # Corrupt or stale metadata must not override the installed pixels.
    keys = {bytes(4): "."}
    palette, grid = {}, []
    for y in range(16):
        row = []
        for offset in range(y * 64, (y+1) * 64, 4):
            px = pixels[offset:offset+4]
            if px not in keys:
                if len(palette) == 62:
                    raise InputError("Current PNG exceeds 62 palette colours; use fresh or reduce its palette")
                key = _KEYS[len(palette)]
                keys[px] = key
                palette[key] = "#" + (px[:3] if px[3] == 255 else px).hex()
            row.append(keys[px])
        grid.append(row)
    return {"source": "png", **_document(palette, {"base": grid})}


def _vector(value, size):
    return isinstance(value, list) and len(value) == size and all(type(n) is int and 0 <= n <= 15 for n in value)


def _line(a, b):
    x, y = a
    dx, dy = b[0]-x, b[1]-y
    steps = max(abs(dx), abs(dy), 1)
    for i in range(steps + 1):
        yield round(x + dx*i/steps), round(y + dy*i/steps)


def _shape(op, points, grid, clip, filled):
    if op == "pixel":
        yield tuple(points[0])
    elif op == "line":
        yield from _line(*points)
    elif op == "curve":
        # Sample a quadratic Bézier with subpixel steps on this fixed canvas.
        previous = points[0]
        for i in range(1, 33):
            t = i / 32
            point = [round((1-t)**2*a + 2*t*(1-t)*b + t*t*c) for a, b, c in zip(*points)]
            yield from _line(previous, point)
            previous = point
    elif op == "polygon":
        edges = list(zip(points, points[1:] + points[:1]))
        for a, b in edges:
            yield from _line(a, b)
        if filled:
            for y in range(16):
                crossings = sorted(x0 + (y-y0)*(x1-x0)/(y1-y0)
                                   for (x0, y0), (x1, y1) in edges if (y0 > y) != (y1 > y))
                for left, right in zip(crossings[::2], crossings[1::2]):
                    for x in range(16):
                        if left <= x <= right:
                            yield x, y
    elif op == "fill":
        x, y = points[0]
        target, seen, todo = grid[y][x], set(), [(x, y)]
        left, top, right, bottom = clip
        while todo:
            x, y = todo.pop()
            if not (left <= x <= right and top <= y <= bottom) or (x, y) in seen or grid[y][x] != target:
                continue
            seen.add((x, y))
            yield x, y
            todo.extend(((x-1, y), (x+1, y), (x, y-1), (x, y+1)))


def _apply(operation, layers, palette):
    if not isinstance(operation, dict):
        raise InputError("expected an operation object")
    op = operation.get("op")
    if not isinstance(op, str) or op not in _POINTS:
        raise InputError("choose pixel, line, curve, polygon, fill or patch")
    fields = {"points", "op", "layer", "clip", "symmetry", "rows" if op == "patch" else "color"}
    if op == "polygon":
        fields.add("filled")
    if operation.keys() - fields or type(operation.get("filled", False)) is not bool:
        raise InputError(f"{op}: expected {', '.join(sorted(fields))}; filled must be boolean")
    name = operation.get("layer", next(reversed(layers)))
    if not isinstance(name, str) or name not in layers:
        raise InputError("select an existing layer or declare it in layers")
    grid = layers[name]
    points = operation.get("points")
    low, high = _POINTS[op]
    if (not isinstance(points, list) or not low <= len(points) <= high or
            not all(_vector(point, 2) for point in points)):
        raise InputError(f"{op}: supply {low if low == high else '3–32'} [x,y] points, integers 0–15")
    clip = operation.get("clip", [0, 0, 15, 15])
    if not _vector(clip, 4) or clip[0] > clip[2] or clip[1] > clip[3]:
        raise InputError("clip needs [left,top,right,bottom], inclusive integers 0–15")
    symmetry = operation.get("symmetry", "")
    if symmetry not in ("", "x", "y", "both"):
        raise InputError("symmetry must be x, y or both")
    if op == "patch":
        rows = _rows(operation.get("rows"), palette, patch=True)
        x0, y0 = points[0]
        if x0 + len(rows[0]) > 16 or y0 + len(rows) > 16:
            raise InputError("patch extends beyond 16x16 canvas")
        edits = ((x0+x, y0+y, key) for y, row in enumerate(rows) for x, key in enumerate(row) if key != "~")
    else:
        color = operation.get("color")
        if not isinstance(color, str) or (color != "." and color not in palette):
            raise InputError("color must be a palette key or . to clear")
        # Resolve the entire fill before mirroring can change connectivity.
        coords = list(_shape(op, points, grid, clip, operation.get("filled", False)))
        edits = ((x, y, color) for x, y in coords)
    for x, y, key in edits:
        for column in ((x, 15-x) if symmetry in ("x", "both") else (x,)):
            for row in ((y, 15-y) if symmetry in ("y", "both") else (y,)):
                if clip[0] <= column <= clip[2] and clip[1] <= row <= clip[3]:
                    grid[row][column] = key


def render(entry: dict, palette: dict, current: bytes | None, block: bool) -> bytes:
    """Render one requested icon in memory. The caller controls scope and publication."""
    if not isinstance(entry, dict) or entry.keys() - {"id", "base", "rows", "layers", "ops"}:
        raise InputError("each sprite takes id, base, rows, layers and ops only")
    validate_palette(palette)
    layers = {}
    base = entry.get("base", "fresh")
    if base == "current":
        if current is None:
            raise InputError("no installed PNG; start with fresh")
        doc = inspect_sprite(current)
        _merge(layers, doc["layers"], doc["palette"], stored=True)
        # A palette entry is shared across the entire image, including hidden layers.
        # Require explicit palette-only updates for global changes.
        if entry.keys() & {"rows", "layers", "ops"}:
            for key, color in palette.items():
                if key in doc["palette"] and color.lower() != doc["palette"][key].lower():
                    raise InputError(f"Use a new palette key instead of {key!r} for localized edits")
        palette = doc["palette"] | palette
    elif base != "fresh":
        raise InputError("base must be fresh or current")
    if len(palette) < 4:
        raise InputError("Supply 4–62 single-letter or digit palette entries, each mapped to #RRGGBB")
    if "rows" in entry:
        layers["base"] = _rows(entry["rows"], palette)
    if "layers" in entry:
        _merge(layers, entry["layers"], palette)
    if len(layers) > 8:
        raise InputError("limit the resulting sprite to 8 layers")
    if not layers:
        layers["base"] = [list("." * 16) for _ in range(16)]
    if "ops" in entry:
        ops = entry["ops"]
        if not isinstance(ops, list) or not 1 <= len(ops) <= 128:
            raise InputError("supply 1–128 operations per sprite")
        for index, op in enumerate(ops, 1):
            try:
                _apply(op, layers, palette)
            except InputError as exc:
                raise InputError(f"operation {index}: {exc}") from exc
    elif base == "fresh" and "layers" not in entry and "rows" not in entry:
        raise InputError("supply rows, layers or ops")
    pixels = _compose(palette, layers)
    if block and any(alpha != 255 for alpha in pixels[3::4]):
        raise InputError("fill all block pixels with opaque colours")
    if not block and 0 not in pixels[3::4]:
        raise InputError("use . for the transparent background")
    png = encode_png(16, 16, pixels)
    data = json.dumps({"version": 1, **_document(palette, layers)}, separators=(",", ":")).encode("ascii")
    # Private ancillary chunk. Editors may copy it, so inspect_sprite verifies the composite.
    body = b"bmEd" + data
    chunk = struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    return png[:-12] + chunk + png[-12:]
