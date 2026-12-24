"""craftctl: honest, local-first prototype interface."""
from __future__ import annotations
import os
import argparse
import json
import sys
from pathlib import Path
from .config import PROFILE
from .doctor import inspect
from .state import Store, StateError
from .validation import InputError
from .workflow import delete_project, new_project, plan_project, approve_spec, generate_project, summary, export_state_markdown
from .fabric import validate_generated
from .build import approval_current, request_build, build_project, tail_log
from .capabilities import CAPABILITIES, available_tasks, handoff
from .kb import search as kb_search
from .diagnostics import project_diagnose


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="craftctl", description="BlockMinion: local-first Fabric starter")
    p.add_argument("--state-db", type=Path, help="Override local SQLite location (for isolated testing)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Inspect OS/JDK/Gradle/Git/Blockbench/Minecraft; no changes")
    sub.add_parser("profiles", help="Print pinned candidate toolchain")
    a = sub.add_parser("kb-search", help="Find relevant Markdown knowledge notes")
    a.add_argument("query")
    a.add_argument("--profile")
    a.add_argument("--limit", type=int, default=8)
    a = sub.add_parser("new", help="Interpret idea and record a new project")
    a.add_argument("--name", required=True)
    a.add_argument("--id", required=True)
    a.add_argument("--package", required=True)
    a.add_argument("--idea", required=True)
    a = sub.add_parser("plan", help="Create dependency task graph")
    a.add_argument("project")
    a = sub.add_parser("approve-spec", help="USER-ONLY: explicitly accept deterministic specification")
    a.add_argument("project")
    a = sub.add_parser("generate", help="Generate approved new Fabric starter source (no overwrite)")
    a.add_argument("project")
    a = sub.add_parser("status", help="Show project, tasks, evidence")
    a.add_argument("project")
    a = sub.add_parser("tasks", help="List task graph state")
    a.add_argument("project")
    a = sub.add_parser("footprint", help="Generate bounded Markdown snapshot to stdout")
    a.add_argument("project")
    a.add_argument("--write", action="store_true", help="Save a bounded STATE.md inside the generated project's metadata folder")
    a = sub.add_parser("validate", help="Validate static file manifest/JSON only")
    a.add_argument("project")
    a = sub.add_parser("request-build", help="Request concrete approval for running Gradle")
    a.add_argument("project")
    a = sub.add_parser("approvals", help="List pending approvals")
    a.add_argument("project")
    a = sub.add_parser("decide", help="USER-ONLY: grant or deny a specific operation")
    a.add_argument("approval_id")
    a.add_argument("decision", choices=["grant", "deny"])
    a.add_argument("--eula", action="store_true", help="Accept the Minecraft EULA for this isolated server run (https://aka.ms/MinecraftEULA)")
    a = sub.add_parser("dispatch", help="Run ONE bounded agent worker on a READY task (uses the user's installed Claude Code)")
    a.add_argument("project"); a.add_argument("--task", default=None, help="Task id; default: first READY task")
    a.add_argument("--provider", choices=["claude-code", "gemini-cli", "antigravity-cli", "fake"], default=None, help="agent runtime for this call; default: the one saved in the UI, else CRAFTCTL_PROVIDER, else claude-code")
    a.add_argument("--fake-reply-file", default=None, help="With --provider fake: file whose content is the worker's reply")
    a = sub.add_parser("requeue", help="USER-ONLY: return a FAILED/WAITING_USER/BLOCKED task to READY")
    a.add_argument("task_id"); a.add_argument("--reason", default="requeued by user")
    a = sub.add_parser("add-task", help="USER-ONLY: add an ad-hoc task to a project board")
    a.add_argument("project"); a.add_argument("--id", required=True, help="Short task suffix, e.g. SAPPHIRE -> <project>:SAPPHIRE")
    a.add_argument("--role", required=True, choices=sorted(__import__("mod_orchestra.capabilities", fromlist=["CAPABILITIES"]).CAPABILITIES))
    a.add_argument("--title", required=True); a.add_argument("--after", nargs="*", default=None, help="Task ids this one depends on")
    a = sub.add_parser("autopilot", help="Show or clear legacy automation preferences. Each execution needs its own approval.")
    a.add_argument("project"); a.add_argument("--allow", choices=["none"])
    a = sub.add_parser("orchestrate", help="USER-ONLY: dispatch READY tasks one after another until you are needed or a budget is hit")
    a.add_argument("project"); a.add_argument("--max-runs", type=int, default=5); a.add_argument("--max-cost-usd", type=float, default=5.0)
    a.add_argument("--max-seconds", type=int, default=3600)
    a.add_argument("--provider", choices=["claude-code", "gemini-cli", "antigravity-cli", "fake"], default=None, help="agent runtime for this call; default: the one saved in the UI, else CRAFTCTL_PROVIDER, else claude-code"); a.add_argument("--fake-reply-file", default=None)
    a = sub.add_parser("add-recipe", help="USER-ONLY (before generate): add a recipe to the spec; returns the spec to DRAFT")
    a.add_argument("project"); a.add_argument("--id", required=True, help="recipe file name, snake_case")
    a.add_argument("--kind", required=True, choices=["shaped", "shapeless", "smelting", "blasting", "smoking", "campfire_cooking"])
    a.add_argument("--result", required=True, help="local id (ruby_block) or namespaced (minecraft:diamond)")
    a.add_argument("--count", type=int, default=1)
    a.add_argument("--pattern", nargs="*", default=None, help="shaped: 1-3 rows, e.g. --pattern 'RRR' 'RRR' 'RRR' or 'R' ' S' ' S' (use spaces for empty)")
    a.add_argument("--key", nargs="*", default=None, help="shaped: SYMBOL=ingredient, e.g. R=ruby S=minecraft:stick P='#minecraft:planks'")
    a.add_argument("--ingredients", nargs="*", default=None, help="shapeless (1-9) or cooking (exactly 1)")
    a.add_argument("--xp", type=float, default=0.0); a.add_argument("--time", type=int, default=200, help="cooking ticks (200 = 10 s)")
    a = sub.add_parser("remove-recipe", help="USER-ONLY (before generate)"); a.add_argument("project"); a.add_argument("--id", required=True)
    a = sub.add_parser("add-drop", help="USER-ONLY (before generate): block drops an item instead of itself (ore-style)")
    a.add_argument("project"); a.add_argument("--block", required=True); a.add_argument("--item", required=True)
    a.add_argument("--min", type=int, default=1); a.add_argument("--max", type=int, default=1)
    a.add_argument("--fortune", action="store_true"); a.add_argument("--silk-touch", action="store_true")
    a = sub.add_parser("add-feature", help="USER-ONLY: add a simple item or block (before generation: spec; after: files + coder task)")
    a.add_argument("project"); a.add_argument("--kind", required=True, choices=["item", "block"]); a.add_argument("--label", required=True); a.add_argument("--id", default=None)
    a.add_argument("--shape", choices=["gem", "ingot", "food", "block"], default=""); a.add_argument("--color", default="")
    a.add_argument("--tool", choices=["pickaxe", "axe", "shovel", "hoe", "none"], default="", help="blocks: effective tool (default pickaxe)")
    a.add_argument("--mining-level", choices=["wood", "stone", "iron", "diamond", "netherite"], default="", help="blocks: tier needed to drop items (default wood)")
    a = sub.add_parser("add-mob", help="USER-ONLY (before generate): add a GeckoLib mob (idle+walk, basic AI, spawn egg, loot)")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True)
    a.add_argument("--behavior", choices=["passive", "hostile"], default="passive"); a.add_argument("--health", type=float, default=10.0)
    a.add_argument("--body-plan", choices=["quadruped", "biped", "bird", "fish", "serpent", "insect", "primate"], default="quadruped", help="base rig the model starts from")
    a.add_argument("--held-item", default="", help="what the mob carries in its main hand: an item id, none, or empty = the best tool/weapon among its drops (biped only)")
    a.add_argument("--speed", type=float, default=0.25); a.add_argument("--width", type=float, default=0.8); a.add_argument("--height", type=float, default=0.9)
    a.add_argument("--attack", type=float, default=3.0, help="hostile only"); a.add_argument("--drops", nargs="*", default=None, help="local ids or minecraft:ids dropped on death")
    a.add_argument("--egg-colors", nargs=2, default=None, help="two hex colors, e.g. 8A6DD1 E6D8FF")
    a.add_argument("--spawn", nargs="*", default=None, help="natural spawning: biomes (overworld | minecraft:plains | #minecraft:is_forest ...)")
    a.add_argument("--spawn-weight", type=int, default=10); a.add_argument("--spawn-group", nargs=2, type=int, default=(1, 3), metavar=("MIN", "MAX"))
    a = sub.add_parser("remove-mob", help="USER-ONLY (before generate)"); a.add_argument("project"); a.add_argument("--id", required=True)
    a = sub.add_parser("set-art", help="USER-ONLY: write the art direction of one entity (what the designer paints it from); empty fields clear it")
    a.add_argument("project"); a.add_argument("--kind", required=True, choices=["item", "block", "food", "mob", "set", "tool", "armor"]); a.add_argument("--id", required=True)
    a.add_argument("--concept", default=""); a.add_argument("--tags", nargs="*", default=[]); a.add_argument("--silhouette", default="")
    a.add_argument("--reference", default="", help="what it should resemble, e.g. 'the Tank from Left 4 Dead'"); a.add_argument("--avoid", nargs="*", default=[], help="what it must not look like, e.g. cartoon 'bright colours'")
    a.add_argument("--mood", nargs="*", default=None, help="dials 0..1 as name=value, e.g. grotesque=0.8 toon=0 (omit to keep the current ones; pass none to clear)")
    a = sub.add_parser("set-carriers", help="USER-ONLY: change which mobs carry a capability behavior (before generate it resets the spec approval; after, the coder wires the change)")
    a.add_argument("project"); a.add_argument("--behavior", required=True, help="the behavior's card id, e.g. infection"); a.add_argument("--mobs", nargs="+", required=True)
    a = sub.add_parser("paint-skin", help="USER-ONLY, no agent: paint models/<mob>.png from a skin recipe file (palette, zones, surface, face); --install also makes it the mob's texture in the game")
    a.add_argument("project"); a.add_argument("--mob", required=True); a.add_argument("--recipe", required=True, type=Path, help="a JSON file: {palette, zones?, surface?, face?, scale?, seed?}"); a.add_argument("--install", action="store_true")
    a = sub.add_parser("edit-model", help="USER-ONLY, no agent: edit an existing mob's model without redesigning it. --scale resizes the model and its hitbox "
                       "together (1.0 = as modeled); before generate it resets the spec approval, after it patches the entity class (or asks the coder when the class has edits)")
    a.add_argument("project"); a.add_argument("--mob", required=True); a.add_argument("--scale", required=True, type=float, help="0.0625-16, e.g. 1.5 for half again as big")
    a = sub.add_parser("change", help="USER-ONLY: a change request on one or several Map cards at once (one coder task with every card's context)")
    a.add_argument("project"); a.add_argument("--cards", nargs="+", required=True, help="card ids; the first is the main one"); a.add_argument("--request", required=True)
    a = sub.add_parser("chat", help="USER-ONLY: talk with the project's coordinator (one message; the reply arrives when its turn runs); --launch runs the plan on screen; --show prints the conversation and the plan")
    a.add_argument("project"); a.add_argument("text", nargs="?", default=""); a.add_argument("--launch", action="store_true"); a.add_argument("--show", action="store_true"); a.add_argument("--discard", action="store_true"); a.add_argument("--skip", type=int, metavar="STEP", help="go on without a step of the launched plan that stopped or is ready")
    a.add_argument("--attach", nargs="+", type=Path, default=[], metavar="FILE", help="files to send with the message: pictures (PNG, JPEG, WebP, GIF), PDFs, text files")
    a = sub.add_parser("ask", help="USER-ONLY: say what you want in your own words; a planner turns it into an ordered plan of the existing requests (coder, designer), chained")
    a.add_argument("project"); a.add_argument("text")
    a = sub.add_parser("animate", help="USER-ONLY: ask the designer for animations on an existing model (shape and texture locked); the coder plays each one "
                       "when you say. --anim \"name|what it does|when it plays\" (add |loop for one that lasts while something holds)")
    a.add_argument("project"); g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--item"); g.add_argument("--projectile"); g.add_argument("--mob"); g.add_argument("--block")
    a.add_argument("--anim", action="append", default=[]); a.add_argument("--remove", nargs="*", default=[]); a.add_argument("--notes", default="")
    a.add_argument("--player", action="append", default=[], help='items: "name|what the player\'s body does" for an --anim of that name (Player Animation Library)')
    a.add_argument("--no-escalate", action="store_true", help="do not send moments the code lacks to the coder first (you know the code has them)")
    a = sub.add_parser("hold", help="USER-ONLY, no agent: declare or change how a 3D item is held (style aim|wield|carry, the axis its front points to, the axis its top points to); "
                       "its model JSON and the in-hand previews are recomputed (F3+T in the game reloads it)")
    a.add_argument("project"); a.add_argument("--item", required=True); a.add_argument("--style", choices=["aim", "wield", "carry"]); a.add_argument("--front"); a.add_argument("--top")
    a.add_argument("--size", type=float, help="this item's size in the hand, 0.3-3 (1 = computed)")
    a = sub.add_parser("hold-tweak", help="USER-ONLY, no agent: fine-tune a hold style for the whole project: --context thirdperson_righthand|firstperson_righthand|ground|fixed|head "
                       "--rotation x y z --translation x y z --scale f (offsets added to the computed pose); --clear removes the style's tweaks")
    a.add_argument("project"); a.add_argument("--style", required=True, choices=["aim", "wield", "carry"]); a.add_argument("--context")
    a.add_argument("--rotation", nargs=3, type=float); a.add_argument("--translation", nargs=3, type=float); a.add_argument("--scale", type=float); a.add_argument("--clear", action="store_true")
    a = sub.add_parser("reinstall-3d", help="USER-ONLY, no agent: run a 3D item's current model through today's installer (wires actions of older installs)")
    a.add_argument("project"); a.add_argument("--item", required=True)
    a = sub.add_parser("make-3d", help="USER-ONLY: ask the designer for a 3D model of one item, tool, weapon or food (costs a designer run; the inventory keeps the icon)")
    a.add_argument("project"); a.add_argument("--item"); a.add_argument("--projectile", help="a projectile the coder gave its own art")
    a.add_argument("--block", help="a block: drawn by its model through a block entity"); a.add_argument("--notes", default="")
    a = sub.add_parser("request-art", help="USER-ONLY: give a custom feature that borrows vanilla visuals its own art (coder lists them -> designer paints -> coder wires)")
    a.add_argument("project"); a.add_argument("--card", required=True)
    a = sub.add_parser("modify-model", help="USER-ONLY: ask the designer to change a mob's existing model (add a tail...) and keep everything else; the install is refused if it "
                       "touched a part you did not open for change. --cancel drops a pending modification")
    a.add_argument("project"); a.add_argument("--mob", required=True); a.add_argument("--request", default="", help="what to change, in your words")
    a.add_argument("--may-change", nargs="*", default=[], help="existing bones it may also change (default: none, it only adds)"); a.add_argument("--cancel", action="store_true")
    a = sub.add_parser("import-model", help="USER-ONLY, no agent: install your own .bbmodel as a mob's model (exported, validated and installed like a designer delivery); "
                       "--from-blockbench installs the edits you saved to models/<mob>.bbmodel")
    a.add_argument("project"); a.add_argument("--mob", required=True); a.add_argument("--bbmodel", type=Path); a.add_argument("--png", type=Path, help="its texture, if not embedded")
    a.add_argument("--from-blockbench", action="store_true")
    a = sub.add_parser("show-art", help="The effective art direction of every entity of a project (written or derived from the theme)"); a.add_argument("project")
    a = sub.add_parser("set-body-plan", help="USER-ONLY (before generate): change the base rig of existing mobs (all when --mobs is omitted); the spec returns to DRAFT")
    a.add_argument("project"); a.add_argument("--plan", required=True, choices=["quadruped", "biped", "bird", "fish", "serpent", "insect", "primate"]); a.add_argument("--mobs", nargs="*", default=None)
    a = sub.add_parser("add-material", help="USER-ONLY (before generate): a tier + tool/armor set (sword, pickaxe, axe, shovel, hoe, helmet, chestplate, leggings, boots)")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True)
    a.add_argument("--ingredient", required=True, help="local item id or minecraft:id used for repair and recipes")
    a.add_argument("--tools", nargs="*", default=[], choices=["sword", "pickaxe", "axe", "shovel", "hoe"]); a.add_argument("--armor", nargs="*", default=[], choices=["helmet", "chestplate", "leggings", "boots"])
    a.add_argument("--durability", type=int, default=None); a.add_argument("--mining-speed", type=float, default=None); a.add_argument("--attack-bonus", type=float, default=None)
    a.add_argument("--mining-level", choices=["wood", "stone", "iron", "diamond", "netherite"], default=None); a.add_argument("--enchantability", type=int, default=None)
    a.add_argument("--defense", nargs=4, type=int, default=None, metavar=("HELMET", "CHEST", "LEGS", "BOOTS")); a.add_argument("--armor-durability", type=int, default=None)
    a.add_argument("--toughness", type=float, default=None); a.add_argument("--knockback-resistance", type=float, default=None); a.add_argument("--no-recipes", action="store_true")
    a.add_argument("--armor-style", choices=["textured", "3d"], default=None, help="3d = GeckoLib armor model designed in Blockbench")
    a.add_argument("--color", default=None, help="#RRGGBB tint for generated textures"); a.add_argument("--accent", default=None)
    a = sub.add_parser("remove-material", help="USER-ONLY (before generate)"); a.add_argument("project"); a.add_argument("--id", required=True)
    a = sub.add_parser("add-food", help="USER-ONLY (before generate): an edible item")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True)
    a.add_argument("--nutrition", type=int, default=4); a.add_argument("--saturation", type=float, default=0.3)
    a.add_argument("--effect", nargs="*", default=None, help="minecraft:regeneration:100:0:1.0 (id:duration_ticks:amplifier:chance)")
    a.add_argument("--always-edible", action="store_true"); a.add_argument("--fast", action="store_true")
    a = sub.add_parser("remove-food", help="USER-ONLY (before generate)"); a.add_argument("project"); a.add_argument("--id", required=True)
    a = sub.add_parser("add-sound", help="USER-ONLY (before generate): register a sound event; you upload the .ogg to assets/<mod>/sounds/<id>.ogg")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True, help="subtitle"); a.add_argument("--category", default="neutral")
    a = sub.add_parser("set-variants", help="USER-ONLY (before generate): stairs/slab/fence/wall variants of a block")
    a.add_argument("project"); a.add_argument("--block", required=True); a.add_argument("--variants", nargs="*", default=[], choices=["stairs", "slab", "fence", "wall"])
    a = sub.add_parser("add-enchantment", help="USER-ONLY (before generate): a data-driven enchantment (damage | protection | fire_aspect)")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True); a.add_argument("--kind", choices=["damage", "protection", "fire_aspect"], default="damage")
    a.add_argument("--max-level", type=int, default=3); a.add_argument("--items", default=None, help="item tag, e.g. #minecraft:enchantable/weapon or #minecraft:enchantable/armor"); a.add_argument("--weight", type=int, default=5)
    a = sub.add_parser("add-ore", help="USER-ONLY (before generate): make a block generate as ore veins in the world")
    a.add_argument("project"); a.add_argument("--block", required=True); a.add_argument("--vein-size", type=int, default=9); a.add_argument("--veins-per-chunk", type=int, default=8)
    a.add_argument("--min-y", type=int, default=-64); a.add_argument("--max-y", type=int, default=64); a.add_argument("--biomes", nargs="*", default=None); a.add_argument("--discard-on-air", type=float, default=0.0)
    a = sub.add_parser("remove-ore", help="USER-ONLY (before generate)"); a.add_argument("project"); a.add_argument("--block", required=True)
    a = sub.add_parser("add-structure", help="USER-ONLY (before generate): a structure from text layers; --layer 'SSS' 'S S' 'SSS' --layer ... (bottom first), --legend S=minecraft:stone_bricks G=gem_block")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True)
    a.add_argument("--layer", action="append", nargs="+", required=True, metavar="ROW"); a.add_argument("--legend", nargs="+", required=True, metavar="C=block")
    a.add_argument("--spacing", type=int, default=32); a.add_argument("--separation", type=int, default=8); a.add_argument("--biomes", nargs="*", default=None)
    a.add_argument("--step", choices=["surface_structures", "underground_structures"], default="surface_structures")
    a = sub.add_parser("add-biome", help="USER-ONLY (before generate): a biome (for your dimensions)")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True); a.add_argument("--base", choices=["plains", "forest", "desert", "taiga", "snowy_plains", "swamp"], default="plains")
    a.add_argument("--temperature", type=float, default=None); a.add_argument("--downfall", type=float, default=None); a.add_argument("--sky", default=None, help="#RRGGBB"); a.add_argument("--fog", default=None); a.add_argument("--water", default=None); a.add_argument("--grass", default=None); a.add_argument("--foliage", default=None)
    a.add_argument("--mobs", nargs="*", default=None, help="local mob ids that spawn here")
    a = sub.add_parser("add-dimension", help="USER-ONLY (before generate): a dimension built from your biomes, with a key item to travel")
    a.add_argument("project"); a.add_argument("--id", required=True); a.add_argument("--label", required=True); a.add_argument("--biomes", nargs="*", default=None)
    a.add_argument("--sky", choices=["overworld", "nether", "end"], default=None); a.add_argument("--fixed-time", type=int, default=None)
    a.add_argument("--noise", choices=["minecraft:overworld", "minecraft:floating_islands", "minecraft:caves", "minecraft:amplified"], default=None); a.add_argument("--key-item", default=None)
    a = sub.add_parser("set-tab", help="USER-ONLY (before generate): give the mod its own creative tab")
    a.add_argument("project"); a.add_argument("--label", default=None, help="omit to remove the tab"); a.add_argument("--icon", default=None, help="local item/block id")
    a = sub.add_parser("request-gametest", help="USER-ONLY: ask approval to run the mod's GameTests (headless test server)"); a.add_argument("project")
    a = sub.add_parser("gametest", help="USER-ONLY: run GameTests with an approval id"); a.add_argument("project"); a.add_argument("--approval-id", required=True)
    a = sub.add_parser("request-smoke", help="USER-ONLY: request a one-use approval to run the dedicated server with the built mod")
    a.add_argument("project")
    a = sub.add_parser("server-smoke", help="USER-ONLY: run the dedicated server smoke (needs a granted approval); records SERVER_BOOT_PASS or opens a repair task")
    a.add_argument("project"); a.add_argument("--approval-id", required=True)
    a = sub.add_parser("interpret-suite", help="USER-ONLY: run the v1 criterion-1 prompts through the real interpreter and score them (creates throwaway projects)")
    a.add_argument("--limit", type=int, default=None); a.add_argument("--provider", choices=["claude-code", "gemini-cli", "antigravity-cli", "fake"], default=None, help="agent runtime for this call; default: the one saved in the UI, else CRAFTCTL_PROVIDER, else claude-code"); a.add_argument("--fake-reply-file", default=None)
    a = sub.add_parser("answer", help="USER-ONLY: answer the interpreter's questions; appends to the idea and reopens the SPEC task")
    a.add_argument("project"); a.add_argument("text")
    a = sub.add_parser("request-client", help="USER-ONLY: review one isolated client launch")
    a.add_argument("project")
    a = sub.add_parser("run-client", help="USER-ONLY: launch the reviewed client once and wait for exit")
    a.add_argument("project"); a.add_argument("--approval-id", required=True)
    a = sub.add_parser("reconcile-execution", help="USER-ONLY: confirm that an interrupted process and its children have stopped")
    a.add_argument("project"); a.add_argument("--confirmed-stopped", required=True, action="store_true")
    a = sub.add_parser("break", help="USER-ONLY test fixture: inject a known fault (missing-import | wrong-mapping | bad-loot-json) so the repair loop can be exercised")
    a.add_argument("project"); a.add_argument("--fault", required=True, choices=["missing-import", "wrong-mapping", "bad-loot-json"])
    a = sub.add_parser("accept-changes", help="USER-ONLY: accept the files a run reported as changed into the manifest (after reviewing `craftctl run <id>`)")
    a.add_argument("run_id")
    a = sub.add_parser("run", help="Show one agent run in full: handoff, error, and the end of its log")
    a.add_argument("run_id"); a.add_argument("--lines", type=int, default=60)
    a = sub.add_parser("runs", help="List agent runs for a project")
    a.add_argument("project")
    a = sub.add_parser("delete", help="USER-ONLY: remove a project from the Footprint (and its workspace with --workspace)")
    a.add_argument("project"); a.add_argument("--yes", action="store_true", help="Required; confirms the deletion")
    a.add_argument("--workspace", action="store_true", help="Also delete the generated directory (only inside the projects root)")
    a = sub.add_parser("backup", help="USER-ONLY: make a backup of a project (its files and its record) to come back to")
    a.add_argument("project"); a.add_argument("--note", default="", help="What this backup is, in your words")
    a = sub.add_parser("backups", help="List the backups of a project, newest first")
    a.add_argument("project")
    a = sub.add_parser("restore", help="USER-ONLY: bring a project back to a backup (the present state is backed up first)")
    a.add_argument("project"); a.add_argument("backup"); a.add_argument("--yes", action="store_true", help="Required; confirms the restore")
    a = sub.add_parser("delete-backup", help="USER-ONLY: delete one backup of a project")
    a.add_argument("project"); a.add_argument("backup"); a.add_argument("--yes", action="store_true", help="Required; confirms the deletion")
    a = sub.add_parser("release", help="USER-ONLY: break a stuck task lease and return the task to READY")
    a.add_argument("task_id"); a.add_argument("--reason", default="released by user")
    a = sub.add_parser("evidence", help="USER-ONLY: record what you observed (BUILD_PASS, CLIENT_BOOT_PASS, SERVER_BOOT_PASS, CONTENT_VERIFIED)")
    a.add_argument("project"); a.add_argument("level", choices=["BUILD_PASS", "CLIENT_BOOT_PASS", "SERVER_BOOT_PASS", "CONTENT_VERIFIED"])
    a.add_argument("--note", default="", help="What exactly you saw (log line, tab, behaviour)")
    a.add_argument("--jar", default=None, help="Path to the built JAR to hash (default: build/libs/<id>-*.jar for BUILD_PASS)")
    a = sub.add_parser("build", help="Execute approved, one-use, unsandboxed Gradle build")
    a.add_argument("project")
    a.add_argument("--approval-id", required=True)
    a = sub.add_parser("diagnose", help="Classify latest Gradle log with bounded known-error fingerprints")
    a.add_argument("project")
    a = sub.add_parser("logs", help="Read bounded latest build log")
    a.add_argument("project")
    a.add_argument("--lines", type=int, default=70)
    a = sub.add_parser("ui", help="Run local-only web UI")
    a.add_argument("--port", type=int, default=8765)
    a = sub.add_parser("projects", help="List all managed projects (table; --json for scripts)")
    a.add_argument("--json", action="store_true")
    sub.add_parser("capabilities", help="List available agent roles and capabilities")
    a = sub.add_parser("next", help="Select currently READY tasks")
    a.add_argument("project")
    a = sub.add_parser("handoff", help="Prepare a bounded task context for a Claude Code worker")
    a.add_argument("project")
    a.add_argument("task_id")
    sub.add_parser("mcp", help="Run stdio MCP server (no approval grant tool exposed)")
    return p


def dispatch(args: argparse.Namespace) -> object:
    if args.command == "doctor":
        return inspect()
    if args.command == "profiles":
        return PROFILE
    if args.command == "kb-search":
        return kb_search(args.query, args.profile, limit=args.limit)
    store = Store(args.state_db)
    pid = getattr(args, "project", None)
    if args.command == "accept-changes":
        with store.tx() as con:
            row = con.execute("SELECT project_id FROM runs WHERE id=?", (args.run_id,)).fetchone()
            pid = row[0] if row else None
    if (pid and args.command not in ("reconcile-execution", "status", "approvals", "validate", "logs", "diagnose")
            and store.get_setting(pid, "execution_lock")):
        raise StateError("Execution in progress or awaiting recovery.")
    if args.command == "new":
        return new_project(store, name=args.name, mod_id=args.id, package=args.package, idea=args.idea)
    if args.command == "projects":
        rows = store.projects()
        if args.json:
            return rows
        return projects_table(rows)
    if args.command == "capabilities":
        return CAPABILITIES
    if args.command == "next":
        return available_tasks(store, args.project)
    if args.command == "handoff":
        return handoff(store, args.project, args.task_id)
    if args.command == "plan":
        return plan_project(store, args.project)
    if args.command == "approve-spec":
        approve_spec(store, args.project)
        return {"status": "SPEC_APPROVED", "project": args.project}
    if args.command == "generate":
        return generate_project(store, args.project)
    if args.command == "status":
        return summary(store, args.project)
    if args.command == "tasks":
        return store.tasks(args.project)
    if args.command == "footprint":
        content = export_state_markdown(store, args.project)
        if args.write:
            from .validation import safe_inside
            project = store.project(args.project)
            if project["status"] not in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"):
                raise StateError("Project workspace is not yet generated")
            root = Path(project["root"])
            target = safe_inside(root, ".mod-orchestra/STATE.md")
            target.write_text(content, encoding="utf-8")
            return {"written": str(target), "length": len(content)}
        return content
    if args.command == "validate":
        return validate_generated(Path(store.project(args.project)["root"]))
    if args.command == "request-build":
        return request_build(store, args.project)
    if args.command == "approvals":
        return store.approvals(args.project)
    if args.command == "decide":
        if args.decision == "grant":
            with store.tx() as con:
                request = con.execute("SELECT * FROM approvals WHERE id=?", (args.approval_id,)).fetchone()
            if not request or not approval_current(store, request["project_id"], dict(request)):
                raise StateError("Approval is expired or no longer current. Request a fresh review.")
        store.decide_approval(args.approval_id, args.decision == "grant", eula=args.eula)
        return {"status": args.decision.upper(), "id": args.approval_id}
    if args.command == "build":
        return build_project(store, args.project, args.approval_id)
    if args.command == "dispatch":
        from .dispatch import dispatch
        from .provider import FakeProvider
        from .dispatch import provider_by_name
        provider = provider_by_name(args.provider) if args.provider else None
        if args.provider == "fake":
            reply = Path(args.fake_reply_file).read_text(encoding="utf8") if args.fake_reply_file else ""
            provider = FakeProvider(reply)
        return dispatch(store, args.project, task_id=args.task, provider=provider)
    if args.command == "requeue":
        return store.requeue(args.task_id, args.reason)
    if args.command == "add-task":
        # Uppercase the task kind only; identifiers after a colon (MODEL:<mob>, CONTENT:<n>) keep their case.
        kind, _, rest = args.id.partition(":")
        tid = f"{args.project}:{kind.upper()}" + (f":{rest}" if rest else "")
        return store.add_task(args.project, tid, args.role, args.title, after=args.after)
    if args.command == "autopilot":
        from .dispatch import autopilot_policy, AUTOPILOT_DEFAULT
        if args.allow is not None:
            store.set_setting(args.project, "autopilot", {k: False for k in AUTOPILOT_DEFAULT})
        return autopilot_policy(store, args.project)
    if args.command == "orchestrate":
        from .dispatch import orchestrate
        from .provider import FakeProvider
        from .dispatch import provider_by_name
        provider = provider_by_name(args.provider) if args.provider else None
        if args.provider == "fake":
            reply = Path(args.fake_reply_file).read_text(encoding="utf8") if args.fake_reply_file else ""
            provider = FakeProvider(reply)
        return orchestrate(store, args.project, max_runs=args.max_runs, max_cost_usd=args.max_cost_usd, max_seconds=args.max_seconds, provider=provider)
    if args.command == "add-recipe":
        from .specedit import add_recipe
        key = dict(kv.split("=", 1) for kv in (args.key or []))
        return add_recipe(store, args.project, recipe_id=args.id, kind=args.kind, result=args.result, count=args.count,
                          pattern=args.pattern, key=key, ingredients=args.ingredients, experience=args.xp, cooking_time=args.time)
    if args.command == "remove-recipe":
        from .specedit import remove_recipe
        return remove_recipe(store, args.project, args.id)
    if args.command == "add-drop":
        from .specedit import add_drop
        return add_drop(store, args.project, block=args.block, item=args.item, count_min=args.min, count_max=args.max,
                        fortune=args.fortune, silk_touch=args.silk_touch)
    if args.command == "add-feature":
        from .content import add_feature
        return add_feature(store, args.project, kind=args.kind, label=args.label, identifier=args.id, shape=args.shape, color=args.color, tool=args.tool, mining_level=args.mining_level)
    if args.command == "add-mob":
        from .specedit import add_mob
        colors = tuple(int(c, 16) for c in args.egg_colors) if args.egg_colors else None
        spawn = {"biomes": args.spawn, "weight": args.spawn_weight, "min_group": args.spawn_group[0], "max_group": args.spawn_group[1]} if args.spawn else None
        if store.project(args.project)["status"] in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"):
            from .models import add_mob_after_generation
            from .spec import Mob, coerce_spawn
            return add_mob_after_generation(store, args.project, Mob(identifier=args.id, label=args.label, behavior=args.behavior, health=args.health,
                                                                     speed=args.speed, width=args.width, height=args.height, attack_damage=args.attack,
                                                                     drops=tuple(args.drops or ()), egg_colors=colors or (0x8A6DD1, 0xE6D8FF), spawn=coerce_spawn(spawn), body_plan=args.body_plan, held_item=args.held_item))
        return add_mob(store, args.project, identifier=args.id, label=args.label, behavior=args.behavior, health=args.health, speed=args.speed,
                       width=args.width, height=args.height, attack_damage=args.attack, drops=args.drops, egg_colors=colors, spawn=spawn, body_plan=args.body_plan, held_item=args.held_item)
    if args.command == "set-art":
        from .content import set_art
        return set_art(store, args.project, args.kind, args.id, concept=args.concept, tags=args.tags, silhouette=args.silhouette, reference=args.reference, avoid=args.avoid,
                       mood=None if args.mood is None else {k.strip(): float(v) for k, v in (p.split("=", 1) for p in args.mood)})
    if args.command == "set-carriers":
        from .content import set_behavior_carriers
        return set_behavior_carriers(store, args.project, args.behavior, args.mobs)
    if args.command == "paint-skin":
        from .content import paint_mob_skin
        import json as _json
        return paint_mob_skin(store, args.project, args.mob, _json.loads(args.recipe.read_text(encoding="utf8")), install=args.install)
    if args.command == "edit-model":
        from .models import set_mob_scale
        return set_mob_scale(store, args.project, args.mob, args.scale)
    if args.command == "change":
        from .modmap import request_change
        return request_change(store, args.project, args.cards[0], args.request, args.cards[1:])
    if args.command == "chat":
        from . import chat as _chat
        if args.launch:
            return _chat.launch(store, args.project)
        if args.discard:
            return _chat.discard(store, args.project)
        if args.skip:
            return _chat.skip_step(store, args.project, args.skip)
        if args.show or not (args.text or args.attach):
            return _chat.view(store, args.project)
        from . import attachments as _att
        for f in args.attach:   # every file is read before any is kept: a wrong path must not leave the others waiting
            if not f.is_file():
                raise InputError(f"No such file: {f}")
        ids = [_att.add(store, args.project, f.name, f.read_bytes())["id"] for f in args.attach]
        return _chat.send(store, args.project, args.text, ids)
    if args.command == "ask":
        from .ask import request_ask
        return request_ask(store, args.project, args.text)
    if args.command == "animate":
        from .animate import request_animate
        kind = next(k for k in ("item", "projectile", "mob", "block") if getattr(args, k))
        anims = []
        for spec_ in args.anim:
            parts = [x.strip() for x in spec_.split("|")]
            if len(parts) < 2:
                raise InputError('--anim "name|what it does|when it plays[|loop]"')
            anims.append({"name": parts[0], "what": parts[1], "when": parts[2] if len(parts) > 2 else "", "loop": len(parts) > 3 and parts[3].lower() == "loop"})
        for spec_ in args.player:
            name, _, body = spec_.partition("|")
            match = next((x for x in anims if x["name"] == name.strip()), None)
            if match is None or not body.strip():
                raise InputError('--player "name|what the body does" needs an --anim with that name')
            match["player"] = body.strip()
        return request_animate(store, args.project, kind, getattr(args, kind), anims, args.remove, args.notes, escalate=not args.no_escalate)
    if args.command == "hold":
        from .model3d import set_hold
        return set_hold(store, args.project, args.item, style=args.style, front=args.front, top=args.top, size=args.size)
    if args.command == "hold-tweak":
        from .model3d import set_style_tweaks, style_tweaks
        ws = Path(store.project(args.project)["root"])
        current = {} if args.clear else style_tweaks(ws, args.project, args.style)
        if args.context and not args.clear:
            t = dict(current.get(args.context) or {})
            if args.rotation: t["rotation"] = args.rotation
            if args.translation: t["translation"] = args.translation
            if args.scale: t["scale"] = args.scale
            current[args.context] = t
        return set_style_tweaks(store, args.project, args.style, current)
    if args.command == "reinstall-3d":
        from .model3d import reinstall_item3d
        return reinstall_item3d(store, args.project, args.item)
    if args.command == "make-3d":
        from .model3d import request_item3d, request_proj3d
        if sum(bool(x) for x in (args.item, args.projectile, args.block)) != 1:
            raise InputError("give --item, --projectile or --block (one)")
        if args.block:
            from .blocks3d import request_block3d
            return request_block3d(store, args.project, args.block, args.notes)
        return request_proj3d(store, args.project, args.projectile, args.notes) if args.projectile else request_item3d(store, args.project, args.item, args.notes)
    if args.command == "request-art":
        from .artreq import request_art_pass
        return request_art_pass(store, args.project, args.card)
    if args.command == "modify-model":
        from . import modeledit
        if args.cancel:
            return modeledit.cancel_model_edit(store, args.project, args.mob)
        return modeledit.request_model_edit(store, args.project, args.mob, args.request, may_change=args.may_change)
    if args.command == "import-model":
        from . import modeledit
        if args.from_blockbench:
            return modeledit.reinstall_from_blockbench(store, args.project, args.mob)
        if not args.bbmodel:
            raise InputError("give --bbmodel <file> (or --from-blockbench)")
        return modeledit.import_model(store, args.project, args.mob, {"bbmodel": args.bbmodel.read_bytes(), "png": args.png.read_bytes() if args.png else b""})
    if args.command == "show-art":
        from .content import list_art
        return list_art(store, args.project)
    if args.command == "remove-mob":
        from .specedit import remove_mob
        return remove_mob(store, args.project, args.id)
    if args.command == "set-body-plan":
        from .specedit import set_body_plan
        return set_body_plan(store, args.project, args.plan, args.mobs)
    if args.command == "add-material":
        from .specedit import add_material
        return add_material(store, args.project, identifier=args.id, label=args.label, ingredient=args.ingredient, tools=args.tools, armor=args.armor,
                            durability=args.durability, mining_speed=args.mining_speed, attack_damage_bonus=args.attack_bonus, mining_level=args.mining_level,
                            enchantability=args.enchantability, armor_defense=tuple(args.defense) if args.defense else None, armor_durability=args.armor_durability,
                            toughness=args.toughness, knockback_resistance=args.knockback_resistance, recipes=(not args.no_recipes), armor_style=args.armor_style, color=args.color, accent=args.accent)
    if args.command == "remove-material":
        from .specedit import remove_material
        return remove_material(store, args.project, args.id)
    if args.command == "add-food":
        from .specedit import add_food
        effects = []
        for raw in (args.effect or []):
            parts = raw.split(":")
            effects.append({"effect": ":".join(parts[:2]), "duration": int(parts[2]) if len(parts) > 2 else 100, "amplifier": int(parts[3]) if len(parts) > 3 else 0, "chance": float(parts[4]) if len(parts) > 4 else 1.0})
        return add_food(store, args.project, identifier=args.id, label=args.label, nutrition=args.nutrition, saturation=args.saturation, effects=effects, always_edible=args.always_edible, fast=args.fast)
    if args.command == "remove-food":
        from .specedit import remove_food
        return remove_food(store, args.project, args.id)
    if args.command == "add-sound":
        from .specedit import add_sound
        return add_sound(store, args.project, identifier=args.id, label=args.label, category=args.category)
    if args.command == "set-variants":
        from .specedit import set_variants
        return set_variants(store, args.project, args.block, args.variants)
    if args.command == "add-enchantment":
        from .specedit import add_enchantment
        items = args.items or ("#minecraft:enchantable/armor" if args.kind == "protection" else "#minecraft:enchantable/weapon")
        return add_enchantment(store, args.project, identifier=args.id, label=args.label, kind=args.kind, max_level=args.max_level, items=items, weight=args.weight)
    if args.command == "add-ore":
        from .specedit import add_ore
        return add_ore(store, args.project, block=args.block, vein_size=args.vein_size, veins_per_chunk=args.veins_per_chunk, min_y=args.min_y, max_y=args.max_y, biomes=args.biomes, discard_on_air=args.discard_on_air)
    if args.command == "remove-ore":
        from .specedit import remove_ore
        return remove_ore(store, args.project, args.block)
    if args.command == "add-structure":
        from .specedit import add_structure
        legend = dict(kv.split("=", 1) for kv in args.legend)
        return add_structure(store, args.project, identifier=args.id, label=args.label, layers=args.layer, legend=legend, spacing=args.spacing, separation=args.separation, biomes=args.biomes, step=args.step)
    if args.command == "add-biome":
        from .specedit import add_biome
        return add_biome(store, args.project, identifier=args.id, label=args.label, base=args.base, temperature=args.temperature, downfall=args.downfall, sky_color=args.sky, fog_color=args.fog, water_color=args.water, grass_color=args.grass, foliage_color=args.foliage, mobs=args.mobs)
    if args.command == "add-dimension":
        from .specedit import add_dimension
        return add_dimension(store, args.project, identifier=args.id, label=args.label, biomes=args.biomes, sky=args.sky, fixed_time=args.fixed_time, noise=args.noise, key_item=args.key_item)
    if args.command == "set-tab":
        from .specedit import set_tab
        return set_tab(store, args.project, label=args.label, icon=args.icon)
    if args.command == "request-gametest":
        from .gametest import request_gametest
        return request_gametest(store, args.project)
    if args.command == "gametest":
        from .gametest import run_gametest
        return run_gametest(store, args.project, args.approval_id)
    if args.command == "request-smoke":
        from .smoke import request_smoke
        return request_smoke(store, args.project)
    if args.command == "server-smoke":
        from .smoke import server_smoke
        return server_smoke(store, args.project, args.approval_id)
    if args.command == "interpret-suite":
        from .suite import run_suite
        from .provider import FakeProvider
        provider = FakeProvider(Path(args.fake_reply_file).read_text(encoding="utf8") if args.fake_reply_file else "") if args.provider == "fake" else None
        return run_suite(store, provider=provider, limit=args.limit)
    if args.command == "answer":
        from .interpreter import answer
        return answer(store, args.project, args.text)
    if args.command == "request-client":
        from .smoke import request_client
        return request_client(store, args.project)
    if args.command == "reconcile-execution":
        from .execution import reconcile_execution
        return reconcile_execution(store, args.project, confirmed_stopped=args.confirmed_stopped)
    if args.command == "run-client":
        from .smoke import run_client
        return run_client(store, args.project, args.approval_id)
    if args.command == "break":
        from .faults import inject_fault
        return inject_fault(store, args.project, args.fault)
    if args.command == "accept-changes":
        from .dispatch import accept_run_changes
        return accept_run_changes(store, args.run_id)
    if args.command == "run":
        from .redact import redact
        for p in store.projects():
            for r in store.runs(p["id"]):
                if r["id"] == args.run_id:
                    tail = ""
                    lp = Path(r["log_path"]) if r.get("log_path") else None
                    if lp and lp.is_file():
                        tail = redact("\n".join(lp.read_text(encoding="utf8", errors="replace").splitlines()[-args.lines:]))
                    return r | {"log_tail": tail}
        raise StateError(f"Run not found: {args.run_id}")
    if args.command == "runs":
        return [{k: v for k, v in r.items() if k != "handoff"} | {"handoff_status": (r["handoff"] or {}).get("status")} for r in store.runs(args.project)]
    if args.command == "delete":
        if not args.yes:
            raise StateError("Refusing to delete without --yes")
        return delete_project(store, args.project, remove_workspace=args.workspace)
    if args.command in ("backup", "backups", "restore", "delete-backup"):
        from . import backups
        if args.command == "backup":
            return backups.create(store, args.project, args.note)
        if args.command == "backups":
            return backups.listing(store, args.project)
        if not args.yes:
            raise StateError(f"Refusing to {'restore' if args.command == 'restore' else 'delete a backup'} without --yes")
        return backups.restore(store, args.project, args.backup) if args.command == "restore" else backups.remove(store, args.project, args.backup)
    if args.command == "release":
        return store.force_release(args.task_id, args.reason)
    if args.command == "evidence":
        from .evidence import record_evidence
        from .execution import execution
        with execution(store, args.project, "observation"):
            return record_evidence(store, args.project, args.level, actor="user", note=args.note,
                                   jar=Path(args.jar) if args.jar else None)
    if args.command == "diagnose":
        return project_diagnose(store, args.project)
    if args.command == "logs":
        return tail_log(store, args.project, args.lines)
    if args.command == "ui":
        from .ui import serve
        serve(store, args.port)
        return None
    if args.command == "mcp":
        from .mcp import run
        run(store)
        return None
    raise AssertionError(args.command)


def projects_table(rows: list[dict]) -> str:
    if not rows:
        return "No projects yet. Create one with: craftctl new --name ... --id ... --package ... --idea ..."
    import datetime as _dt
    cols = ["id", "name", "status", "spec", "created"]
    data = [[r["id"], r["name"], r["status"], r["spec_state"],
             _dt.datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d %H:%M")] for r in rows]
    widths = [max(len(c), *(len(d[i]) for d in data)) for i, c in enumerate(cols)]
    line = lambda cells: "  ".join(c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()
    return "\n".join([line(cols), line(["-" * w for w in widths])] + [line(d) for d in data])


def main(argv: list[str] | None = None) -> int:
    try:
        result = dispatch(parser().parse_args(argv))
        if result is not None:
            print(json.dumps(result, indent=2, ensure_ascii=False) if not isinstance(result, str) else result)
        return 0
    except (InputError, StateError, OSError, KeyError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
