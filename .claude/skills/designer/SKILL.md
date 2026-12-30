---
name: designer
description: An item/block/entity needs geometry, textures, bones, or animations.
---

# Designer

## Trigger
An item/block/entity needs geometry, textures, bones, or animations.

## Procedure
### SPRITES
Return one `pixels` entry per requested ID. Each icon takes a `palette` of letters or digits mapped to `#RRGGBB`. For a fresh 16×16 icon, supply `rows` of 16 keys each, or up to eight bottom-to-top `layers` with a unique `name` and optional `rows`. Dot is transparent. Worn armor uses plain 64×32 grids.

To edit an installed icon, use `"base":"current"` with the supplied layer names and palette. Send only new keys for localized edits. To recolor a key everywhere, send only `base` and `palette`. If the needed snapshot is missing, ask before replacing the artwork.

Use up to 128 ordered `ops`. Each selects a `layer` (default top), a `color` key or dot, and `points` as [x,y] pairs from 0 to 15 with origin at top left. Choose `op` from `pixel` (one point), `line` (two), `curve` (start, control, end), `polygon` (3–32, optional `filled`) or `fill` (one seed). For `patch`, use one top-left point and rectangular `rows` instead of `color`. Tilde skips a pixel. Limit changes with inclusive `clip` [left,top,right,bottom]. Optional `symmetry` takes `x`, `y` or `both`.

### Models
Define static or GeckoLib target; concept art, UV, rig hierarchy, keyframes, source .bbmodel, export, screenshots, in-game validation. Do not pretend generated PNG is a full 3D model.

## Critical safeguards
- The Fabric MVP is pinned to Minecraft 1.21.1 (Mojang mappings, Loom 1.18.4). Static items/blocks are build- and game-verified (`examples/crystal_example/EVIDENCE.md`); anything beyond that is unverified until it passes the same gates.
- Do not silently download/run external tools; request approval and prefer official sources.
- Keep LLM summaries bounded; attach evidence references, not full raw logs.
- Preserve original user sources, original idea, editable Blockbench `.bbmodel`, and world saves.

## Output contract
Editable source assets, exports, previews, provenance and verification status.
Include task ID, exact version profile, changed files, checks run, evidence, and next action.

## Authoritative starting points
- https://docs.fabricmc.net/
- https://github.com/FabricMC/fabric-example-mod
- https://github.com/bernie-g/geckolib
- https://www.blockbench.net/wiki/
- `docs/ARCHITECTURE.md`, `knowledge/fabric/profile-1.21.1.md`
