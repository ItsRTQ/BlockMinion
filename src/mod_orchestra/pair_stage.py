"""Private, disjoint inputs and verified outputs for a single Coder/Designer pair."""
from __future__ import annotations

import hashlib
import re
import tempfile
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path, PureWindowsPath

from . import artreq, code_bridge, design_assets, fabric_integrations, model3d, model_storage
from .execution import safe_path
from .provider import TaskEnvelope
from .spritepaint import read_icon
from .state import StateError
from .validation import IDENTIFIER, InputError


_INPUTS = ("src", "models/items3d", "models/sprites", ".mod-orchestra/generation-manifest.json",
           ".mod-orchestra/items3d", artreq.EVENTS_FILE, "build.gradle", "gradle.properties", "settings.gradle")
_MAX_STAGE = 32 * 1024 * 1024
_RESERVED = tuple("/" + key.casefold() for key in model3d.support_java("example.mod"))


def _scan(root, *, live=False):
    """Bound the walk as well as individual reads. Never follow a worker-created alias."""
    pending = [safe_path(root, name) for name in _INPUTS] if live else [safe_path(root)]
    remaining = 128 * 1024 * 1024 if live else _MAX_STAGE
    seen = set()
    while pending:
        path = pending.pop()
        if not path.exists():
            if not live or path.relative_to(root).as_posix() not in _INPUTS:
                raise StateError("A file disappeared during the project check.")
            continue
        if path.is_dir():
            for entry in path.iterdir():
                rel = entry.relative_to(root).as_posix()
                key = rel.casefold()
                if (key in seen or len(rel) > 240 or "\\" in rel or ":" in rel
                        or entry.name.endswith((" ", ".")) or PureWindowsPath(entry.name).is_reserved()):
                    raise StateError("Ambiguous path in the project or worker's workspace.")
                seen.add(key)
                if len(seen) > 8192:
                    raise StateError("Too many files for parallel work.")
                pending.append(safe_path(root, rel))
            continue
        if path.stat().st_size > min(remaining, 8 * 1024 * 1024):
            raise StateError("The parallel workspace size limit was exceeded.")
        with path.open("rb") as stream:
            data = stream.read(min(remaining, 8 * 1024 * 1024) + 1)
        if len(data) > min(remaining, 8 * 1024 * 1024):
            raise StateError("The project changed during the size check.")
        remaining -= len(data)
        yield path.relative_to(root).as_posix(), data


def _digest(data):
    return hashlib.sha256(data).digest()


class Stages:
    """Both workers read a frozen subset. Only the controller can publish captured bytes."""

    def __init__(self, root: Path, pid: str, coder: dict, designer: dict):
        self.root, self.pid = root, pid
        self.tasks = {"coder": coder["id"], "designer": designer["id"]}
        if not IDENTIFIER.fullmatch(pid) or not coder["id"].startswith(pid + ":"):
            raise StateError("The paired tasks must belong to the selected project.")
        item = re.fullmatch(pid + r":ITEM3D:([a-z][a-z0-9_]{1,49})", designer["id"])
        self.item = item.group(1) if item else None
        if not item and not re.fullmatch(pid + r":SPRITES:[0-9]+", designer["id"]):
            raise StateError("Only fresh item models and pixel assignments can run in parallel.")
        self.sprite_names = set(designer.get("sprite_names", []))
        if not item and not self.sprite_names:
            raise StateError("Select the sprite targets before running the pair.")
        self.icons = {f"src/main/resources/assets/{pid}/textures/{folder}/{name}.png"
                      for name in ([self.item] if item else self.sprite_names)
                      for folder in (("item",) if item else ("block", "item", "models/armor"))}
        self.outputs = {f"{model3d.DIR}/{self.item}{ext}" for ext in design_assets._OUTPUTS} if item else set()
        self.workspaces = {}
        self._baseline = {}
        self._inputs = {role: {} for role in self.tasks}
        self._validated = {}
        self._cleanup = ExitStack()

    def _code_path(self, rel):
        if re.fullmatch(r"src/main/java/(?:[a-z][a-z0-9_]*/)+[A-Za-z_][A-Za-z0-9_]*\.java", rel):
            return not ("/mixin/" in rel or "/mixins/" in rel or rel.casefold().endswith(_RESERVED))
        return bool(re.fullmatch(rf"src/main/resources/(?:assets/{self.pid}/lang|"
                                 rf"data/{self.pid}/(?:recipe|loot_table|advancement|tags))/"
                                 r"(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.json", rel))

    def __enter__(self):
        try:
            for role in self.tasks:
                self.workspaces[role] = Path(self._cleanup.enter_context(tempfile.TemporaryDirectory(prefix="bm-pair-")))
            total = 0
            reserved = self.outputs.copy()
            if self.item:
                reserved.update(f"{model3d.DIR}/{self.item}_{tag}_preview.png" for tag in ("hand", "firstperson"))
                reserved.add(f".mod-orchestra/items3d/{self.item}.icon-model.json")
                reserved.update(f"src/main/resources/assets/{self.pid}/{folder}/item/model3d/{self.item}{ext}"
                                for folder, ext in (("textures", ".png"), ("geo", ".geo.json"),
                                                    ("animations", ".animation.json")))
            for rel, data in _scan(self.root, live=True):
                self._baseline[rel] = _digest(data)
                if self.item and (rel.casefold() in reserved
                                  or rel.casefold().startswith(f"{model3d.DIR}/{self.item}_render")):
                    raise StateError("An item model already exists. Run this design separately.")
                if self._code_path(rel):
                    role = "coder"
                    code_bridge._safe_text(data.decode("utf8"))
                elif rel in self.icons:
                    role = "designer"
                else:
                    continue
                total += len(data)
                if total > _MAX_STAGE:
                    raise StateError("The parallel workspace size limit was exceeded.")
                target = safe_path(self.workspaces[role], rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(data)
                self._inputs[role][rel] = self._baseline[rel]
            if self.item:
                # The bundled MCP accepts basenames only and cannot paint a PNG. This
                # copy of the approved icon is a new output, not a live model input.
                stage = self.workspaces["designer"]
                try:
                    texture = read_icon(safe_path(stage, next(iter(self.icons))))
                except InputError as exc:
                    raise StateError("A valid installed item icon is required for parallel 3D work.") from exc
                folder = stage / model3d.DIR
                folder.mkdir(parents=True)
                (folder / f"{self.item}.png").write_bytes(texture)
            return self
        except BaseException:
            self._cleanup.close()
            raise

    def __exit__(self, *args):
        self._cleanup.close()

    def envelope(self, original: TaskEnvelope) -> TaskEnvelope:
        role = original.role
        if (original.project_id != self.pid or original.task_id != self.tasks.get(role)
                or original.workspace != self.root or original.design_request or original.hook_side):
            raise StateError("This assignment cannot use the paired workspace.")
        workspace = self.workspaces[role]

        def local(text):
            for root in (str(self.root).replace("\\", "\\\\"), str(self.root), self.root.as_posix()):
                text = re.sub(re.escape(root), lambda _: workspace.as_posix(), text, flags=re.I)
            return text

        brief = local(original.extra_instructions)
        if role == "coder":
            scope = (f"Only edit non-mixin Java under src/main/java, assets/{self.pid}/lang JSON or "
                     f"data/{self.pid}/recipe, loot_table, advancement or tags JSON under src/main/resources. "
                     "The controller owns rendering support, configs, models and all artwork. "
                     "Return BLOCKED if your task requires any output outside this scope.")
        elif self.item:
            # The usual hold check addresses the live project. Keep all user notes.
            brief = brief.replace(model3d.LIVE_HOLD_CHECK, "", 1)
            scope = (f"Use the Blockbench MCP rooted at {model3d.DIR}/. Use only basenames in tool arguments, "
                     f"including file={self.item}.bbmodel and png_file={self.item}.png. Create an Item model "
                     f"with modid={self.pid}, identifier={self.item} and 16x16 resolution. Bind the supplied copy "
                     "of the icon with bbmodel_geckolib_set_texture. Export geometry and animations and render "
                     f"{self.item}_render.png. The controller handles hold previews after validation. "
                     "In changed_files report all five workspace-relative paths, including the supplied texture: "
                     + ", ".join(sorted(self.outputs)) + ".")
        else:
            scope = "Return pixels for the assigned sprites in the handoff. Write no files. Use changed_files: []."
        instructions = ("\n\n## Parallel assignment\nWork only inside this private workspace. Project MCP tools "
                        "are unavailable. Never delete files. List every changed file with a relative slash path. "
                        + scope)
        return replace(original, staged=True, workspace=workspace, packet=local(original.packet),
                       title=local(original.title), extra_instructions=brief + instructions)

    def validate(self, role: str, handoff: dict):
        self._validated.pop(role, None)
        try:
            self._validate(role, handoff)
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise StateError("Could not verify the paired worker's output.") from exc

    def _validate(self, role, handoff):
        reported = handoff.get("changed_files")
        if (not isinstance(reported, list) or any(not isinstance(path, str) for path in reported)
                or len(set(reported)) != len(reported)):
            raise StateError("Expected a unique list of changed files.")
        stage = self.workspaces[role]
        before = self._inputs[role]
        after = dict(_scan(stage))
        if before.keys() - after.keys():
            raise StateError("A paired worker removed a project input.")
        edits = {rel: data for rel, data in after.items() if _digest(data) != before.get(rel)}
        if set(reported) != edits.keys():
            raise StateError("The worker's changed files do not match its private workspace.")
        if role == "coder":
            if not edits:
                raise StateError("The coder did not deliver any changes.")
            for rel, data in edits.items():
                if not self._code_path(rel):
                    raise StateError("The Coder changed a file outside its assignment.")
                text = data.decode("utf8")
                code_bridge._safe_text(text)
                if rel.endswith(".java"):
                    if (fabric_integrations._ANNOTATION.search(text) or
                            (rel in before and fabric_integrations._ANNOTATION.search(
                                safe_path(self.root, rel).read_text(encoding="utf8")))):
                        raise StateError("Fabric hook changes require a separate review.")
                elif not isinstance(code_bridge._parse(text), dict):
                    raise StateError("Expected a JSON object for a Minecraft resource.")
        elif self.item:
            if edits.keys() != self.outputs:
                raise StateError("The Designer must deliver only the five assigned item model files.")
            assignment = TaskEnvelope(self.pid, self.tasks[role], role, "", stage, "")
            info = design_assets._assignment(assignment) | {"scope": "model", "edit": False}
            assets = design_assets.validate_assets(assignment, stage / model3d.DIR, info)
            if any(data != edits[f"{model3d.DIR}/{self.item}{ext}"] for ext, data in assets.items()):
                raise StateError("The model changed during validation.")
        else:
            pixels = handoff.get("pixels")
            if edits or not isinstance(pixels, dict) or pixels.keys() != self.sprite_names:
                raise StateError("The Designer must return only the requested sprite grids without editing files.")
        self._validated[role] = edits

    def check_current(self):
        if {rel: _digest(data) for rel, data in _scan(self.root, live=True)} != self._baseline:
            raise StateError("The project changed while the pair was working. Review it before trying again.")

    def check_target(self, target):
        """Also cover derived installer writes, including new files and preview images."""
        rel = target.relative_to(self.root).as_posix()
        if rel in self._baseline:
            if (not target.is_file() or target.stat().st_size > _MAX_STAGE
                    or _digest(target.read_bytes()) != self._baseline[rel]):
                raise StateError("A publication target changed during the paired run.")
        elif target.exists():
            raise StateError("A publication target is already in use.")

    def publish(self, role):
        """Called under model_storage.installation after both workers have stopped."""
        if role not in self._validated:
            raise StateError("The worker's output has not been validated.")
        for rel, data in self._validated.pop(role).items():
            target = safe_path(self.root, rel)
            self.check_target(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            model_storage.install_bytes(target, data)
