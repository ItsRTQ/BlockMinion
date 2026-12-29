---
name: interpreter
description: New project idea, change request, or ambiguous user wish.
---

# Interpreter

## Trigger
New project idea, change request, or ambiguous user wish.

## Procedure
1. Read the user's idea (and any `[user answer]` lines appended to it). Keep their wording for labels; derive snake_case identifiers.
2. Follow the task's creative scope and Coordinator procedure. Use `choice` for two meaningful alternatives. Keep unaccepted ideas out of the draft. A budget limits execution and spending only.
3. Use the task schema for items, blocks, tabs, recipes, drops, gear, foods, mobs, sounds, enchantments, ores, structures, biomes and dimensions. Use the recipes skill for patterns and vanilla IDs. Describe custom gameplay such as armor abilities, GUI or commands under `behaviors` with observable acceptance criteria. Keep unresolved constraints in `unknowns`.
4. Prefer vanilla defaults for minor details and list them in `assumptions`. Check supplied vanilla notes, conflicts with standard actions, repeatable rewards, resource loops and progression resets. Ask one question about the most consequential unresolved tradeoff before drafting. Respect rejected alternatives. Record uncertainty instead of claiming verification.
5. Submit WAITING_USER with `reply` and a single `choice` or plain question in `questions` when needed. Otherwise provide the structured draft `spec`. The controller validates and stores the proposal for user review and approval. Never edit files or the database.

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
