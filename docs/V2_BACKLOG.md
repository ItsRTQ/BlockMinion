# v2 backlog

## Beyond the first release

- Extend on-demand quota checks to more providers when they offer a supported account command that can run without a model turn. Claude Code currently reports its five-hour and weekly balances through existing worker sessions. Historical charts, alerts and quota-based routing remain deferred. Current readings are informational and never switch providers or start paid work.

- Extend same-mod pairing beyond independent coding and new item models or sprite requests. Evaluate additional design types, reviewed providers, mixed-provider routing and wider task groups with separate permissions. Coordination across UI servers and CLI processes and automatic resumption after restart remain deferred.

- Evaluate standalone sprite tasks for Antigravity and Gemini through the reviewed designer workflow. Larger editable textures and layered worn armor remain deferred.

- Extend removal beyond individually tracked recipes only when ownership and shared references can be verified. Items, blocks, mobs and mechanics need evidence that existing worlds can migrate or recover safely. Keep ambiguous assets until reviewed.

- Include incomplete copies with missing ownership records and temporary files still locked after the retry limit in the proposed storage review. Preserve those files until the creator can review them.

- Offer a storage review for legacy imports, old launches and backups whose original project has been removed. Show the owner, size, and recovery impact before the creator chooses what to remove. Keep automatic cleanup limited to disposable files BlockMinion can identify.

- Extend saved-world comparisons beyond verified recipe unlocks to other reviewed progression changes. Require separate reconnect and rollback evidence for multiplayer.

- Extend shared-base verification to indirect registrations and multi-class factories when their relationship can be established reliably.
- Consider non-contiguous sample selection across independent outcomes once the creator can review dependencies. The current chooser starts at the beginning of the plan.
- Consider a picker for multiple isolated test worlds and profiles outside the supported 1.21.1 save format. Keep normal Minecraft saves private.
- Extend installation guides to additional dependency types when the controller can verify their versions. The current guide supports the project's pinned Fabric stack.

The first release still requires its own RPG, upgrade, rollback and installation checks under the [compatibility contract](UPDATE_COMPATIBILITY.md).

## Conversational start follow-ups

- Expand preservation checks to more ways of describing unchanged mechanics as new creator examples surface. Keep real changes to costs and cooldowns visible during review.

- Extend local gear comparisons to more registration patterns and stats after verifying how each contributes to the actual gameplay value. Arbitrary handwritten item logic and modded equipment modifiers need separate support.
- Investigate stronger comparison of paraphrased or split outcomes during plan review. The current review catches direct carryovers and leaves interpretation of broader changes to the creator.

- Consider deeper economy analysis for chains of recipes, mixed inputs, fuel, tags and interactions with other installed mods. Keep the scope of the current planning checks clear.

- Test older worlds separately from custom mob registration. Cross-version data conversion and support for handwritten registration patterns remain deferred.

- Evaluate a dedicated development client path that can compile changed inputs under explicit approval. Today Test uses the reviewed build and a separate client decision. Keep live animation playback and management of archived mob previews for later.

- Consider adjustable chat and plan widths if desktop playtests show the default split needs more room for long proposals. User-defined pane layouts remain deferred.

- Keep the desktop background passive. Live effects, customization controls and additional project queries for decoration are outside the MVP.

- Evaluate whether creators understand a proposal without opening its development steps. Track missing trade-offs and misleading summaries across languages and providers. Retain access to the original steps for older plans without requiring another paid call.

- Extend the English and Spanish clarification checks as real playtests reveal missed decisions or unnecessary questions. Keep the current Minecraft 1.21.1 planning references versioned. Additional loader profiles and broader reference coverage need their own verification.

- Keep coding response recovery local and deterministic. Cross-provider response formats and automatic repair calls remain out of scope. An invalid response must not silently authorize another paid request.

- Keep bounded coding approval scoped to Antigravity. Mixed coding and design automation, additional providers and cost forecasts need separate evidence. Validate proposed Minecraft changes against a real client, dedicated server and representative mod combinations before claiming compatibility.

- Plan Ollama as the first local model provider and Codex as a separate future adapter. Use the provider registry to verify model discovery, supported roles and approval behavior before enabling either integration. Reuse the controller's local removal checks.

- Reviewed coding can now request supported vanilla tag additions and optional Fabric hooks for a single step. Retest the hook behavior and mod compatibility in an isolated client and server. Direct repair and research through Antigravity, additional tag families and arbitrary changes to other namespaces remain outside that route.

- The current update flow keeps a single working draft alongside a saved build. A branch browser, multiple simultaneous drafts, comparisons across arbitrary versions and importing unrelated JARs remain outside the first release. The MVP still needs world migration and recovery evidence before claiming compatibility.
- Keep creative scope independent of provider spending. Evaluate richer choice artwork and provider selection by stage after testing the existing two-ship interaction. Cross-provider automatic implementation needs its own approval design. Keep unsupported stages explicit.

- The creator confirmed that Ovis-Moon opened and closed in Minecraft after preparation and that the Cyborg Alien recolor affected only the requested areas. Keep the separate download and launch reviews when extending this flow to other environments.

- Retest the compact Settings return path, one-step Send, pending attachments and a skin recolor from an existing project with real accounts. Semantic selection of exposed skin, shading and shared UVs needs visual review. Unsupported mixed plans and stages requiring code still need an explicitly chosen capable provider.

- Advanced options displays the active Minecraft and loader versions. Selecting a different profile remains deferred.

- Retest the shared chat view on existing projects. Version history with independently editable copies remains future work. Package downloads the current JAR. Installation guides, dependency bundles and a clean installation rehearsal remain open.
- Continue the [role review](CONVERSATION_ROLES.md) with playable sample checkpoints after plan approval. Keep each [execution approval](EXECUTION_APPROVALS.md) separate from the agent budget. Gemini and Antigravity support restricted planning and manual controller-mediated 3D design. Antigravity also supports reviewed coding steps in feature and change plans. Retest the nine-step Ovis-Moon plan with a real account. Mixed coding and design runs, coupled player animation and direct file attachments remain deferred for these adapters.
- Exercise the [update contract](UPDATE_COMPATIBILITY.md) with real isolated saves and multiplayer rollback. The compatibility check now requires a trusted rehearsal for the selected pair. It cannot produce that evidence itself.

## Other deferred work

Ideas that do not advance a v1 criterion (`docs/V1_DEFINITION.md`). Nothing here is built before `v1.0.0`.

- R7 World Builder: biomes, features, structures, dimensions, seed testing.
- R9 First-run setup wizard, desktop packaging.
- R10 Distribution, auto-update, telemetry opt-in, beta program. [Manual release validation](../CONTRIBUTING.md#release-checks) leaves distribution and tagging separate.
- R11 NeoForge / newer Minecraft profiles.
- Mobs beyond "simple": bosses, phases, custom AI, custom sounds, variants, natural spawning.
- MCP Resources/Prompts (M6), official MCP SDK migration (M7).
- Guard hardening against indirection (A7) beyond the controller boundary.
- Evidence carry-over by artifact hash: when a rebuilt JAR's SHA-256 equals one already CLIENT/CONTENT-verified, inherit that evidence instead of asking the user to re-test (identical artifact ⇒ identical behaviour).
- Session cost telemetry: per-session agent spend summary (`craftctl costs`) to tune orchestrate budgets from data (2026-10-21 session: ≈$6.60; repairs $0.40–0.62 each; one unguarded qa run $2.11, since prevented by E1).
- Detecting the optional Blockbench Desktop app in Settings does not enable live editing. The v1 designer uses the jasonjgardner headless server only, as decided on 2026-10-22. The [Blockbench MCP audit](../knowledge/blockbench/mcp-audit.md) covers the deferred live options including sosadly/blockbench-mcp and adhi-jp.
- **Mod Map** (branch `v2/mod-map`, not merged before v1.0.0): feature cards + derivation graph; change requests scoped to a card; custom feature requests with acceptance criteria. First step of carril 2; next: GUI/networking/data skills and a GameTest harness so custom features get automated checks.
- 3D `java_block` items/blocks in the generator (held weapons, furniture blocks): emit `models/item|block/*.json` with the 1.21.1 element/rotation/display validators and the handheld/block presets from `knowledge/blockbench/formats-java-1.21.1.md`; GeckoLib `GeoItemRenderer` path (`builtin/entity` + `BuiltinItemRendererRegistry`) for animated items.
- GeckoLib locators + `particle_effects`/`sound_effects` keyframes (footstep dust, attack sparks) in the blockbench server and skill.
- Profile migration notes for 1.21.4+: client item definitions (`assets/<ns>/items/*.json`, `minecraft:item_model`) replace `overrides`; `EntityModel<EntityRenderState>` for any vanilla `ModelPart` code; see §8 of the formats note.
- Rig library follow-ups (jointed limbs and the attack clip landed 2026-11-04): a third joint (hand/foot) and a `death` clip with `hold_on_last_frame` + entity removal delay; UV-rectangle opacity check against the PNG in `validate_model_files`; optional `body_plan` inference from the interpreter's mob text (only with a zero-false-positive vocabulary); "import your own .bbmodel" from the UI (decided 2026-11-04: v2).
- Animation states beyond idle/walk/attack: `run` (speed threshold), `hold` state clips with part visibility via scale 0 (carrying, sitting), and an optional `emote` one-shot the controller can trigger from a command; learned from community models on 2026-11-05.
- Skins: patterns beyond plain zones and bands (plates, straps, scales, fur tufts), a mirror of the painter for non-head faces (snout, beak, visor), a held-item texture check, and re-painting existing mobs from the UI without a MODEL task.
- Art direction follow-ups: variant masks per kind (several sword/axe/helmet silhouettes chosen from the tags) so the placeholders are not one template before a designer runs; art sheets for enchantments, structures, biomes and dimensions; an interpreter pass that writes sheets for projects whose spec predates them (today the derivation fills in).
- Icons: design the icons of items added after generation automatically too (today they get the placeholder until Redesign is used), a per-project switch to turn the automatic first design off, and a before/after view of a redesign in the contact sheet.
- Behaviors: edit or add a behavior from the Spec tab (today the answer box asks the interpreter to change it, and the Mod Map adds cards by hand after generation), a cost estimate per behavior before approving, and a spec with only behaviors (a mod with no generated content) once the generator supports an empty scaffold.

## Creative freedom: what is left
- Painter as a toolbox of generic operations (fill, noise, gradient, scatter, line) with no presets and no suggested values; today it is presets (`flesh`, `rotten`, `hide`, `cloth`) plus free hand painting.
- Mood dials and reference images in the icons and armor redesign dialogs (today only mobs have them).
- A way to measure how different two or three designs of the same prompt are (proportions, palette) so variety can be checked and not only hoped for.
- Proportion dials (head size, shoulder and limb mass, hunch) over the existing body plans, if the scaffold turns out to be the main reason designs look alike. Per-bone scale (GeckoLib `GeoBone.setScaleX/Y/Z` at render time) is the cheap way in: like `Mob.scale`, it touches neither the geometry nor the skin.

## Editing models after generation: what is left
- More edits without an agent next to `edit-model --scale`: per-bone scale (above), separate width/height scale (`withScale(w, h)` in the renderer plus `EntityDimensions`), and the interpreter reading sizes from the user's words ("a giant", "tiny").
- Install my Blockbench edits for 3D items and projectiles (export, validate without the render, install as a user revision, re-wire actions); today they can be opened but edits there do not reach the game.
- Player animations, later: PAL's first-person mode (THIRD_PERSON_MODEL) as an alternative to fp_ parts, player animations not tied to an item (emotes, movement), and a player rig with bend helpers.
- 3D blocks, later: a collision/selection shape that follows the model, a facing property (GeoBlockRenderer turns by FACING when the block has one), 3D block items in the inventory, and block variants (stairs, slabs) of a 3D block.
- 3D items, later: enchantment glint on the 2D inventory icon of a 3D item, 3D block items, Modify for 3D items, an option to make every weapon 3D on the first run, hold previews in textured colour, and a left-hand preview.
- Art for coder-made content, later: projectiles as spec content (seen and edited in Spec before generation, A of the original proposal), 3D GeckoLib projectiles and entity models requested by the coder (today only flat textures), and showing pending and painted coder art on the feature card.
- Bring back an earlier version of a model: every version now keeps its `.bbmodel`, geo and animation; a "use this version" button would reinstall one (and a side-by-side render of before and after a modification).
- Recolour without an agent: the texture's real palette as chips, change one colour and keep each pixel's lightness (shading and detail stay).
- Use my model, later: per-face UV models, Molang expressions in keyframes, and a model whose bones the entity code expects under other names (held_item).
- A general `regenerate` for projects made by an older generator: rewrite only the files whose hash is still the generator's, and hand the rest to the coder as a diff. `edit-model` applies that rule to one line of one file.
- Mod Map 2.0 follow-ups (2026-11-13): persist the automatic cell of each card (today remembered per session, so a reload can move cards the user never placed when a card is added); nest a folder by dropping it on another (today: "Move into…" in its inspector); curved or routed bundles when several share an axis; a "classic" flat view if anyone misses it; touch pinch; rule editor for user-defined tag inference; AI-suggested classification kept reviewable (nothing uses an agent to classify today); `craftctl` commands for folders.
- Chat files follow-ups (2026-11-14): attach to a Map card's "Modify with Minion" and to New feature (today only the chat carries files); delete a sent file / prune old ones (today they stay in `attachments/`); audio (agents cannot listen; would need a transcript); archives; "use this very PNG as the texture" as a first-class action (today the worker is told the path and the request decides).
- Chat follow-ups (2026-11-14): real art for the chat button (frames or an SVG in parts: today its life is CSS on the one PNG); in a small window the chat panel still covers the map's expanded note (make the panel movable or resizable).
- Mapping code the tool did not write (2026-11-15). `made.inventory` reads any Fabric mod's registrations. Next, in order: (1) give the **investigator** role (it exists, read-only, and nothing ever gives it a task) a real task: it receives what the reader found and says, for each thing, what it is, what it does, which feature it belongs to and which files implement it; the controller checks every answer against the inventory and shows them as proposals the user adopts; (2) read data-only content (JSON under `data/<mod>/`) and assets; (3) import an outside mod as a project: inventory, then investigator, then cards, with no generator baseline.
- Research beyond art: reference pictures saved in the project (rights and size to decide), research for behaviour (what the coder builds), research offered by the planner (Ask) and from the buttons (Make it 3D, Animate), a sheet the user can read and edit in the UI before the next step runs.
- Skills by task, next: measure with real runs how often a coder asks for a skill it was not given (`orchestra_skill` calls in the logs) and move words accordingly.
- Split the `blockbench` skill by what a task does (model, animation, texture, armor) so ANIMATE and the 3D item/block/projectile tasks load only their part. Its sections mix the three today; rewrite it and compare real designer runs before and after.
- Plan steps that become tasks late: today every step of a chat plan is turned into tasks at Launch, so a step that needs what an earlier step creates (a 3D model of a projectile whose sprite the art pass before it paints) cannot be in the same plan. Let a step stay pending and be turned into its task when the step before it is done.
- UI-only use: close the gaps listed as GAP in `tests/test_ui_parity.py` (recipes and block drops, the creative tab, a mob's body plan after it is added, sounds, block variants, accepting outside changes, making a release). An answer box on a waiting step of the chat's plan (today it is in Activity and Tasks).
- Fork a project: a copy that is its own mod (new id, so its asset namespace, Java package and data paths are renamed in every file) and starts unverified with no task history. Backups cover going back; a fork is for two mods that grow apart. Also for backups: a limit or a clean-up of old automatic ones, and a backup made by itself before a plan is launched.
