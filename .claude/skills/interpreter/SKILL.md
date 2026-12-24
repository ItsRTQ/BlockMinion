---
name: interpreter
description: New project idea, change request, or ambiguous user wish.
---

# Interpreter

## Trigger
New project idea, change request, or ambiguous user wish.

## Procedure
1. Read the user's idea (and any `[user answer]` lines appended to it). Keep their wording for labels; derive snake_case identifiers.
2. Explore material choices with the Coordinator procedure. Keep optional ideas in `reply` until the creator accepts them. A budget limits execution and spending only.
3. Use the task schema for items, blocks, tabs, recipes, drops, gear, foods, mobs, sounds, enchantments, ores, structures, biomes and dimensions. Use the recipes skill for patterns and vanilla IDs. Describe custom gameplay such as armor abilities, GUI or commands under `behaviors` with observable acceptance criteria. Keep unresolved constraints in `unknowns`.
4. Prefer vanilla defaults for minor details and list them in `assumptions`. Ask at most three material questions, preferably one or none. Ask first when the choice determines the design.
5. Submit WAITING_USER with `reply`, `questions` and the structured draft `spec`. A blocking clarification can omit the draft. The controller validates and stores the proposal for user review and approval. Never edit files or the database.

## Critical safeguards
- The Fabric MVP is pinned to Minecraft 1.21.1 (Mojang mappings, Loom 1.18.4). Static items/blocks are build- and game-verified (`examples/crystal_example/EVIDENCE.md`); anything beyond that is unverified until it passes the same gates.
- Do not silently download/run external tools; request approval and prefer official sources.
- Keep LLM summaries bounded; attach evidence references, not full raw logs.
- Preserve original user sources, original idea, editable Blockbench `.bbmodel`, and world saves.

## Output contract
A versioned ModSpec with acceptance criteria and explicit unresolved questions.
Include task ID, exact version profile, changed files, checks run, evidence, and next action.

## Authoritative starting points
- https://docs.fabricmc.net/
- https://github.com/FabricMC/fabric-example-mod
- https://github.com/bernie-g/geckolib
- https://www.blockbench.net/wiki/
- `docs/ARCHITECTURE.md`, `knowledge/fabric/profile-1.21.1.md`
