"""Bounded read-only checks for Java 1.21.1 saves. Never rewrite player NBT.

Collect only a local digest of the relevant typed fields. Preserve raw bytes,
including tags, to reject unrecognized changes rather than guess conversions.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import uuid
import zipfile
import zlib
from io import BytesIO

from .state import StateError, Store

_LIMIT = 8 * 1024 * 1024
_FIELDS = {b"Inventory", b"EnderItems", b"SelectedItemSlot", b"XpLevel", b"XpP", b"XpTotal",
           b"abilities", b"recipeBook", b"Score", b"Tags", b"ForgeCaps", b"cardinal_components"}
_SIZE = {1: 1, 2: 2, 3: 4, 4: 8, 5: 4, 6: 8}
_ERROR = "Unrecognized Minecraft 1.21.1 world or player data. The saved version is unchanged."


def _read(path, *, level, book=None):
    """Read the fields directly under Data, Player or the player root only."""
    if path.stat().st_size > _LIMIT:
        raise StateError(_ERROR)
    try:
        with gzip.open(path, "rb") as stream:
            raw = stream.read(_LIMIT + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise StateError(_ERROR) from exc
    if len(raw) > _LIMIT:
        raise StateError(_ERROR)
    stream = BytesIO(raw)

    def take(size):
        if size < 0 or size > len(raw) - stream.tell():
            raise StateError(_ERROR)
        return stream.read(size)

    def number(size):
        return int.from_bytes(take(size), "big", signed=size == 4)

    def string():
        return take(number(2))

    remaining = 150_000
    fields = {}
    embedded = False
    identity = None
    version = None

    def parse(tag, depth, location=""):
        nonlocal remaining, version, identity, embedded
        remaining -= 1
        if depth > 64 or remaining < 0:
            raise StateError(_ERROR)
        if tag in _SIZE:
            take(_SIZE[tag])
        elif tag in (7, 11, 12):
            take(number(4) * {7: 1, 11: 4, 12: 8}[tag])
        elif tag == 8:
            string()
        elif tag == 9:
            item, count = number(1), number(4)
            if count < 0 or count > remaining or item > 12:
                raise StateError(_ERROR)
            for _ in range(count):
                parse(item, depth + 1)
        elif tag == 10:
            seen = set()
            while kind := number(1):
                name = string()
                if name in seen:
                    raise StateError(_ERROR)
                seen.add(name)
                start = stream.tell()
                child = {("level", b"Data"): "data", ("data", b"Player"): "player"}.get((location, name), "")
                if child == "player":
                    if kind != 10:
                        raise StateError(_ERROR)
                    embedded = True
                if location == "book" and name in (b"recipes", b"toBeDisplayed"):
                    # Only these two lists can grow as a result of an unlock.
                    element, count = number(1), number(4)
                    if kind != 9 or not 0 <= count <= remaining or element not in ((8,) if count else (0, 8)):
                        raise StateError(_ERROR)
                    remaining -= count
                    ids = {string() for _ in range(count)}
                    if len(ids) != count:
                        raise StateError(_ERROR)
                    book[name] = ids
                    continue
                if book is not None and location == "player" and name == b"recipeBook":
                    if kind != 10:
                        raise StateError(_ERROR)
                    parse(kind, depth + 1, "book")
                    continue
                parse(kind, depth + 1, child)
                if location == ("data" if level else "player") and name == b"DataVersion" and kind == 3:
                    version = int.from_bytes(raw[start:stream.tell()], "big")
                if location == "book":
                    fields["book." + name.hex()] = (kind, hashlib.sha256(raw[start:stream.tell()]).hexdigest())
                if location != "player":
                    continue
                if name == b"UUID":
                    if kind != 11 or stream.tell() - start != 20:
                        raise StateError(_ERROR)
                    value = uuid.UUID(bytes=raw[start + 4:stream.tell()])
                    if value.int == 0:
                        raise StateError(_ERROR)
                    identity = str(value)
                if name in _FIELDS or b":" in name:
                    fields[name.hex()] = (kind, hashlib.sha256(raw[start:stream.tell()]).hexdigest())
        else:
            raise StateError(_ERROR)

    if number(1) != 10:
        raise StateError(_ERROR)
    string()
    parse(10, 0, "level" if level else "player")
    if version != 3955 or stream.tell() != len(raw) or ((not level or embedded) and not identity):
        raise StateError(_ERROR)
    return identity, Store.digest("progress", fields)


def client_identity(world):
    """Reuse a singleplayer save's verified host, including pre-pin test worlds."""
    if world is not None:
        host, _ = _read(world / "level.dat", level=True)
        if host:
            return host
    return "801d569e-1f63-44f8-8b53-5d368b2c9d1d"


def progress(world, files):
    """Preserve separate embedded and offline records, even for the host UUID."""
    players = {}
    identity, digest = _read(world / "level.dat", level=True)
    if identity:
        players[identity] = {"host": digest}
    for file in files:
        if not file.startswith("playerdata/") or not file.endswith(".dat"):
            continue
        identity, digest = _read(world / file, level=False)
        if file != f"playerdata/{identity}.dat":
            raise StateError(_ERROR)
        players.setdefault(identity, {})["offline"] = digest
    for identity, record in players.items():
        # Time played and other routine session counters change on every join.
        # They remain in the byte-exact backup, outside the progress verdict.
        record["advancements"] = files.get(f"advancements/{identity}.json")
    return len(players), Store.digest("players", players)


def _json(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise StateError(_ERROR)
        return result

    try:
        value = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(value, dict):
            raise StateError(_ERROR)
        return value
    except (ValueError, RecursionError) as exc:
        raise StateError(_ERROR) from exc


def _additions(old_jar, new_jar, pid):
    """Limit exceptions to new recipe IDs in the verified draft and their unlock advancements."""
    prefix = f"data/{pid}/"
    recipes, rewards = set(), {}
    remaining = _LIMIT
    try:
        with zipfile.ZipFile(old_jar) as old, zipfile.ZipFile(new_jar) as new:
            entries = set(new.namelist()) - set(old.namelist())
            if len(set(new.namelist())) != len(new.namelist()):
                raise StateError(_ERROR)
            for path in entries:
                if not path.startswith(prefix):
                    continue
                match = re.fullmatch(r"(recipe|advancement)/([a-z0-9_.\-/]+)\.json", path[len(prefix):])
                if not match:
                    continue
                kind, name = match.groups()
                if kind == "advancement" and not name.startswith("recipes/"):
                    continue
                remaining -= new.getinfo(path).file_size
                if remaining < 0:
                    raise StateError(_ERROR)
                data = _json(new.read(path))
                key = f"{pid}:{name}"
                if kind == "recipe" and isinstance(data.get("type"), str):
                    recipes.add(key)
                elif kind == "advancement":
                    reward, criteria = data.get("rewards"), data.get("criteria")
                    if (isinstance(reward, dict) and set(reward) == {"recipes"}
                            and isinstance(reward["recipes"], list) and reward["recipes"]
                            and all(isinstance(r, str) for r in reward["recipes"])
                            and isinstance(criteria, dict)):
                        rewards[key] = set(reward["recipes"]), set(criteria)
    except (zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
        raise StateError(_ERROR) from exc
    return {key.encode(): key for key in recipes}, rewards


def _advancements(world, files, name):
    if name not in files:
        return {}
    path = world / name
    if path.stat().st_size > _LIMIT:
        raise StateError(_ERROR)
    return _json(path.read_bytes())


def compare(original, before, world, after, old_jar, new_jar, pid):
    """Return only aggregate results. Never persist UUIDs or individual recipe lists."""
    def offline(files):
        return {name for name in files if name.startswith("playerdata/") and name.endswith(".dat")}

    records = offline(before)
    if records != offline(after):
        return False, True, 0
    recipes, rewards = _additions(old_jar, new_jar, pid)
    players = {}
    for name in ["level.dat", *sorted(records)]:
        old_book, new_book = {}, {}
        host = name == "level.dat"
        old_id, old_digest = _read(original / name, level=host, book=old_book)
        identity, digest = _read(world / name, level=host, book=new_book)
        if old_id != identity:
            return False, True, 0
        if not identity:
            continue
        if (old_digest != digest or old_book.keys() != new_book.keys()
                or any(not old_book[k] <= new_book[k] for k in old_book)):
            return False, False, 0
        learned = new_book.get(b"recipes", set()) - old_book.get(b"recipes", set())
        shown = new_book.get(b"toBeDisplayed", set()) - old_book.get(b"toBeDisplayed", set())
        if not learned <= recipes.keys() or not shown <= learned:
            return False, False, 0
        allowed = {recipes[k] for k in learned}
        # Embedded and offline copies of the same player must agree on additions.
        if players.setdefault(identity, allowed) != allowed:
            return False, False, 0

    for identity, additions in players.items():
        name = f"advancements/{identity}.json"
        if before.get(name) == after.get(name):
            continue
        old = _advancements(original, before, name)
        new = _advancements(world, after, name)
        if name not in after or any(k not in new or new[k] != value for k, value in old.items()):
            return False, False, 0
        for key in new.keys() - old.keys():
            data = new[key]
            if key == "DataVersion" and key not in old and data == 3955:
                continue
            if (key not in rewards or not rewards[key][0] <= additions
                    or not isinstance(data, dict) or set(data) != {"criteria", "done"}
                    or data["done"] is not True or not isinstance(data["criteria"], dict)
                    or not data["criteria"] or not data["criteria"].keys() <= rewards[key][1]
                    or not all(isinstance(v, str) and v for v in data["criteria"].values())):
                return False, False, 0
    return True, False, len(set().union(*players.values()))
