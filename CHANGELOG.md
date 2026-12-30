# Changelog

## Unreleased

- **Model quota.** Open Settings & environment to compare your providers without changing which one runs your mod. Check Antigravity’s shared limits on demand, see the five-hour and weekly percentages Claude Code reports during runs, or record a manual reading for Claude Code or Gemini CLI. Readings show their source, check time and any known reset time.

- **Minions in action.** Set the shared worker limit to two or three in Settings to let Claude Code work on independent code and artwork for the same mod. The default is one. Activity shows both roles and queued projects. BlockMinion checks each worker's changes before applying them, keeps completed work when the other worker fails and pauses if edits conflict. Two calls can use quota before the next spending check.

- **Editable sprites.** The Designer can revise part of a 16×16 item icon or block texture, preserve layers and recolor a shared shade. BlockMinion generates a close-up preview of accepted icons.

- **Blockbench detection.** Settings now recognizes Blockbench Desktop in standard Windows and macOS locations even when the app is missing from `PATH`. The desktop app remains optional.

- **Remove a recipe in chat.** Review the recipe, its recipe book unlock and the ingredients you keep. Launch applies the change locally. BlockMinion stops if another feature needs the recipe or it cannot verify which files belong to it.

- **Restore recovery.** BlockMinion keeps the original project files until the restored files and project record are ready together. Interrupted restores can be recovered after confirming that the previous operation stopped.
- **Edits and attachments.** A failed designer handoff keeps the previous installation and pending edit available. Attachment changes roll back with the chat record.
- **Less repeated storage.** Rechecking an update can reuse a verified, identical saved-world backup. A failed client startup now participates in normal test-log retention. Temporary files get limited cleanup retries only when BlockMinion can verify ownership.

- **Project storage.** Model imports use temporary files, repeated previews share unchanged artwork, and closed edits release their working copies. New backups and update drafts leave out old import scratch files.
- **Build and test cleanup.** BlockMinion protects the last verified release JAR during a rebuild and keeps the newest test log for each operation. Older temporary runs are eligible for cleanup only when their files are recognized and unchanged. A saved world protects the whole run.
- **Windows project recovery.** Generation briefly retries temporary file locks after checking the staged files and destination again. When a discarded draft stays locked, the next app startup can remove its verified leftovers without touching a newer draft.

- **Sample requests in chat.** Ask in English or Spanish to try part of a plan first. When that plan has a safe stopping point, the sample choice appears above the steps and the full launch stays separate.
- **Test an update with the same player.** The isolated Minecraft client reuses the saved host identity. The world check reports newly unlocked recipes separately and still flags missing items, XP, player records and existing progress.

- **Reuse planned equipment code.** When a plan calls for a shared base, BlockMinion checks the new item registration and flags unrelated implementations. The remaining variants keep that dependency after a sample.

- **Try a sample first.** In an eligible chat plan, choose where the sample ends and see what will wait. After trying the current build, review the remaining work or stop there.
- **Check a saved world.** Update drafts can verify a local test backup, restore it in isolation, and prepare a copy for a separately approved test. BlockMinion flags missing saves and changes to tracked player progress. Multiplayer migration remains unverified.
- **Download installation instructions.** The arrow next to Package offers the current JAR, a guide in English or Spanish, and a release report in one ZIP. Package still downloads the JAR directly.

- **Windows game files.** Test now recognizes valid cached Minecraft assets and Fabric libraries in deeply nested update drafts.
- **Fewer interruptions for stat changes.** Keeping existing abilities, cooldowns and recipes unchanged no longer prompts a choice about adding a new ability limit.

- **Edit a plan before approving it.** Choose what to include or postpone, describe the first playable sample and add your own checks. Save locally, request a revision and compare it with the original before launching.
- **Edit individual pieces or groups of gear.** Compare damage or durability, choose the exact pieces and apply the change in an update draft. The saved version remains available.

- **Gameplay checks.** Across all scopes, BlockMinion can flag a tradeoff before a proposed change goes ahead. For example, a cooldown on a shield could also stop ordinary blocking. Review the relevant checks in English or Spanish.

- **Prepare game files before testing.** BlockMinion checks the project cache before opening Minecraft. Downloads and client launches still have separate approvals.
- **Remember accessibility setup.** After a successful test session, the next isolated client can reuse completed onboarding and supported accessibility settings from the same project.
- **Custom mobs.** New Fabric mobs use Fabric’s custom entity registration path. Older generated registrations can be updated from Mobs while preserving registry IDs and saving behavior.

- **Test from chat.** Choose Test after an edit to review the required build and then confirm opening the game. Build and Rebuild remain available separately.
- **Features and Mobs.** Items includes tracked additions such as shields and blocks. Appearance shows the current mob, Animations lists installed clips, and Design history holds older previews. Softer chat and plan backgrounds reveal the constellation.
- **Plan review.** Instructions to preserve an existing energy cost are less likely to trigger a warning about a new cost.

- **Review a plan while you type.** On desktop the project chat stays centered until a plan arrives. The plan then opens beside the conversation in a distinct purple panel. Revisions put the proposed changes first.

- **Quieter workspace.** Removed the background grid behind projects. The feature map keeps its existing layout and controls.

- **See what changes in play.** Chat plans can group several development steps under one short explanation. A double jump can be a single sentence. For larger changes, expand **Details** for gameplay specifics or inspect the full steps before choosing a revision or launching.

- **Decide how a feature plays before planning it.** When an ability could use a cooldown, energy or both, the Coordinator can ask with two ships and an editable answer. Drafts and existing mods share this behavior. A focused request such as changing a particle color can go straight to the plan.
- **Compare a revision without losing your plan.** While you clarify an unlaunched plan, the original stays available. Expand either version to see its steps, then choose **Keep current plan** or **Use revised plan**. Launch stays separate.

- **Retry a stopped Antigravity coding step.** BlockMinion accepts a single JSON response with common Markdown formatting. If parsing fails, the diagnostic identifies the affected document and gives a line and column when available, without copying private code into the error.

- **Resume a stopped coding step.** BlockMinion accepts longer, formatted explanations for special Minecraft changes. Use **Retry and continue** on the saved plan to request a fresh explanation without rerunning completed steps.

- **See what your provider can run.** Chat explains a blocked Launch or Resume before a coding call. Antigravity can propose adding items, blocks and enchantments to supported Minecraft tags. BlockMinion checks and merges those entries locally, preserving existing values. For example, a shield can join the durability enchantment tag.
- **Review special changes only when needed.** When a step requires changing Minecraft at startup, review the gameplay reason and allow that change for one attempt or pause. BlockMinion handles the technical scope. Test compatibility in isolation.

- **Launch an Antigravity coding plan in one click.** Review what Google receives and the maximum number of CLI runs directly on the plan. Ordinary coding steps continue automatically after validated edits, up to 12 per approval. Stop after the current step or resume later. Retries, builds and game launches require separate decisions. Claude Code keeps its existing workflow.

- **Choose creative scope.** Minimal asks only for essentials. Medium allows one optional improvement per proposal. Custom explores alternatives one decision at a time. When a choice matters, pick Scout, Orbiter, both when compatible, or write another idea. Edit the answer before sending it. Picking an option costs nothing.
- **Point to one piece.** Type `@` in chat to select an individual tool, armor piece or block variant. The map still shows the set together. The coordinator can trace shared settings, relationships and reported mechanics before planning a change.
- **Run a reviewed plan.** Chat keeps up to 32 steps and asks for a split above that limit. With a provider that can implement the plan directly, Launch reviews the spending threshold before proceeding through dependent tasks. Resume plan asks again. Mediated designs keep their individual reviews. Builds and game sessions still need separate approval.
- **Try an update safely.** Choose **New update** on a project with a current build. The draft has its own working files and build state. Reopening continues your draft. **Discard draft** asks before removing its changes and returning to the saved version.

- **Recover missing game files and Fabric launch libraries.** If an offline launch fails because game assets or required Fabric libraries are missing, **Prepare game files** offers a new one-use download review. It also recognizes this failure on reopening a project. Preparation keeps the current build and leaves the game closed. **Test** asks separately before opening Minecraft.

- **Rebuild after editing a previously built project.** An ordinary `.gradle` cache directory no longer counts as a new Gradle script. The project header shows the planning mascot before a build. If a real discrepancy blocks execution, **Review changes** explains the issue and lets you check again without granting permission.

- **Build and test from chat.** The project header offers **Build** on first use and **Rebuild** after an accepted change, including a texture edit. Review the project and tools, then choose **Approve and build** for one attempt. The building mascot follows the running build and stays still with reduced motion. You can review a failure and retry from the same page. **Test** asks separately before opening the game.

- **Recolor an existing mob without creating animations.** Texture-only designers preserve the existing clip set, including custom names and an empty animation collection. New mob designs still require their gameplay clips.

- **Send a message in one step.** The composer names the provider and warns about possible charges. Send requests one reply. Starting a chat and saving a draft stay local. File attachments are available for generated projects with Claude Code. Text-only providers can continue without sending pending files.
- **Return from Settings.** The compact header control keeps the conversation in view. Back takes you to the originating project and tab, with your draft intact.
- **Launch an eligible design plan.** Gemini CLI and Antigravity CLI can prepare supported designer steps from chat. Review each request before starting it. For a skin recolor, the controller checks the model and protects geometry, bone names, UVs and animations. Inspect the preview to confirm the intended colors and regions.

- **3D design with Gemini CLI and Antigravity CLI.** Review the assigned model and confirm up to four text calls. BlockMinion uses its local Blockbench MCP to validate, render and export the designer's work. Check the result under More → Features → Mobs. Claude Code keeps its own designer and programming tools. Build and game permissions remain separate.

- **Return to your mod in chat.** Drafts and generated projects share a project view with progress, next actions, recovery and access to the existing tools. Ask for ideas explicitly before approving a plan. Saving the conversation stays local.
- **Test and Package.** The selected version needs a current controller build. Review one isolated launch or download the verified JAR. A download makes no claim about gameplay or existing worlds.
- **Execution permissions.** Each build, including a retry, needs a fresh decision on the reviewed inputs. Autopilot stops at permission gates. Server runs require separate EULA acknowledgement. Gemini and Antigravity keep their settings and can plan using restricted text-only sessions.
- World update compatibility requires evidence of migration and restoration for the exact version pair. This release adds the evidence check only.
- Shorter temporary folder names keep long mod names from unnecessarily consuming the Windows path limit during generation. Project IDs and final locations stay the same.

- **Start a mod in chat (UI-01).** Name the mod and describe your idea. The home screen previews a unique, read-only Mod ID as you type. BlockMinion chooses the Java package automatically and lets you override it in Advanced options. Reopen the project from the sidebar to continue the same conversation and see its version. Saving text never starts a provider or generates mod source.
- Advanced options shows the active Minecraft version and mod loader version above the optional Java package.
- **Choose English or Español.** The first visit starts in English. Choose a language on the home screen, in the projects panel or in settings. The choice follows you in this browser on the same local address. Switching languages preserves pending text and keeps messages in their original language.
- Autopilot budget dialogs accept a comma or a point as the decimal separator. Invalid amounts and values outside 0.50–50 USD stop the request before approval.
- Documented the [update and recovery contract](docs/UPDATE_COMPATIBILITY.md) with synthetic player comparisons, [conversation roles](docs/CONVERSATION_ROLES.md) and [execution approval gaps](docs/EXECUTION_APPROVALS.md). These design reviews do not change permissions or establish game compatibility.
- Pushes to `dev` run two Ubuntu Python checks. Full CI runs manually on the `dev` release candidate before promotion to `prod`. Feature pushes and pull requests no longer trigger CI.

## v0.16.0-prealpha — 2026-12-15

Everything below landed on `dev` since `v0.15.0-prealpha`.

- **Fix: the project menu**: the three dots open wherever you click inside their button (a press moved the button from under the
  pointer, so only its very middle worked), the button is larger, and **Delete project…** is red text like the rest of the menu instead of a
  filled red block with unreadable text.
- **Backups**: before a change you are not sure about, make a backup from the project's menu in the sidebar (**Make a backup**, or
  **Backups…** to name it and see the list). Restoring one brings the project back as it was: its files and its record (spec, cards, tasks,
  chat, evidence). A restore first makes a backup of the present, so it can be undone. Build caches and the worlds you played in are not
  part of a backup and are never touched. Backups live in `<home>/backups/<project>/`, outside the project's folder.
- **A menu on each project**: three dots to the right of a project's status light in the sidebar open its options. **Delete project** moved
  there from the project's header, so a project can be deleted without opening it; deleting one that is not open leaves the open one open.
- **Fix: an approval id could not be used from the command line about once in 64 times**: ids are random and one that began with "-"
  was read as an option (`craftctl decide: error: the following arguments are required`). Ids the tool makes no longer start with "-" or "_".
- **`python -m blockminion ui`**: the tool answers to its own name. A small `blockminion` package forwards to the same CLI, so
  `python -m blockminion <command>`, `python -m mod_orchestra.cli <command>` and `craftctl <command>` are one thing. Reinstall once
  (`python -m pip install -e .`) to get it. The guard blocks the user's own commands under the new name as well.
- **A worker that asks can be answered**: when a worker stopped with a question, the only choices were to run it again (it asked again)
  or to take it to the chat. An answer box now sits under the question in Activity and under the waiting task in Tasks: your answer goes
  into that task's instructions, next to what it asked, and the task is ready to run again.
- **Nothing is CLI-only by accident**: a test lists every command only the user may run and requires a place in the UI for each, or a
  stated reason. The gaps it found are written down (recipes, block drops, the creative tab, a mob's body plan after it is added, sounds,
  block variants after the block is added, accepting outside changes, making a release).
- **The coder's skills by task, for the tasks the tool writes too**: wiring a model in, registering content and playing animations loaded all
  fifteen coder skills. Their briefs say exactly what to do, so the same choice is now made from them (the core plus what the brief names;
  the rest one tool call away).
- **A projectile without art says what to do first**: asking for a 3D model of a projectile that has no sprite of its own was refused with
  "is not a projectile with its own art". The coordinator now sees which projectiles have art and which made things do not (and the feature
  that makes each), and is told to plan the art pass alone and offer the 3D model as the next plan; if a plan still names one, the problem
  says which feature needs the art pass, or that the thing must be adopted first.
- **No more commands for you to run**: workers ended their runs with lines like `craftctl build <project>` and Activity showed them in a box
  with copy buttons, although every one of those steps is a button in Now. Agents are no longer asked for commands (the handoff contract and
  every role file say so): what a worker may ask you is a question or a decision, in plain words, and Activity shows only that. Commands that
  older runs listed are no longer displayed. The interpreter's proposal lists its questions themselves instead of `craftctl answer …` lines.
- **A plan step is not done until all of its work is**: asking the chat for a 3D model of a projectile (or an item or a block) ran the
  designer, marked the step done, and left the game drawing the old sprite, because the coder task that switches the renderer is created when
  the model is accepted and the plan did not know it. The same happened to art a coder asked for (painted by the designer, then placed by the
  coder). Work that a step's own work calls for now joins that step: the plan shows "1 of 2 parts finished", Start runs the next part, and the
  step after it keeps waiting. A plan launched before this change does not pick up tasks it already missed: run those from the task list.
- **The coordinator only talks and plans**: its role no longer has the tool that starts other agents, and its role file now describes the chat
  (agree on the goal, propose the plan) instead of delegating tasks. A chat turn can no longer start a worker before Launch, so every step still
  waits for your click. No role may start another agent; the tool dispatches tasks.
- **A researcher finds out how things look and move**: the coordinator can put a **research** step ahead of an art step when how a thing
  looks or moves decides whether the result is right and your words do not settle it. The researcher searches the web and reports; the tool
  writes a short reference sheet in the project (`references/ref-N.md`: how it looks, how it moves in order, where each fact comes from, what
  was not confirmed) and the worker of the step that named it reads it before it starts. You see the step in the plan and can skip it.
  A sheet is material to look at, never an order, and it is text and links only: nothing is downloaded.
- **A model per role**: Environment → Agent runtime now takes a model for every role (Claude Code too; `CRAFTCTL_CLAUDE_MODEL` in a
  terminal) and, under "A model per role", one for each role that runs tasks: a lighter one where the work is talking and planning, a
  stronger one where it is building. Empty boxes change nothing: with none set, a run is started exactly as before.
- **A run is given its own role alone**: the eleven other roles are no longer described to every agent.
- **The coder loads the skills its task touches**: a feature or a change used to carry all fifteen of the coder's skills, most of its prompt.
  Now it carries the core (how the coder works, GameTests, events) plus the ones the request talks about, and lists the others by name: the
  coder reads any of them in full with one tool call (`orchestra_skill`) before writing that part. On 25 written-out requests the coder's
  role text went from about 14.7k to about 4.9k tokens on average (characters ÷ 4, not telemetry) with no needed skill missed. Tasks the tool
  writes itself (wiring a model, registering content) and every other role are unchanged. Requests in Spanish find the same skills.
- **A designer that only paints is not given the Blockbench skill**: painted art for a mechanic and item sprites are made with a script, so
  those runs no longer carry the designer's largest skill (about 4.8k tokens, characters ÷ 4). Every task that works on a model keeps it.

## v0.15.0-prealpha — 2026-11-15

Everything below landed on `dev` since `v0.14.0-prealpha`.

- **Content beyond the spec is tracked**: what a coder makes while building a feature (a projectile, an effect, a particle…) is a card of the map,
  linked to its feature, and no longer disappears from the tool in a long project. Features → Other content also reads the code and lists what is
  registered in the game and tracked by nothing, for you to adopt or ignore.
- **Coders build one mechanic for many pieces**: every coder brief now says to build shared behaviour once and let each piece contribute only its
  values, to notice repetition, and never to change a sibling that was not asked about.
- **Mod Map 2.0**: the map is a space you travel through. Folders are dots; zooming into one enters it (no double click), zooming out leaves it; a feature
  is a dot, then a compact card, then a full card. Click a card for a small note beside it, **Expand** for its details, **Focus** for only what it
  connects to (Direct, Extended, Custom), **Modify with Minion** to write a change for a coder. Smart folders (Auto, Suggest, Manual; a feature can be
  shown in several), tags (inferred and your own), search, filters (types, relations, recipes, tags; hide or dim), relations bundled by scale, a
  breadcrumb with Back and Forward. Folders, tags and positions are saved as view metadata: they never change the mod and are never sent to an agent.
- **Files in the chat**: attach pictures (PNG, JPEG, WebP, GIF), PDFs and text files to a message with Attach, by dropping them or by pasting a
  screenshot (`craftctl chat … --attach FILE`). The coordinator opens them, and the plan names which files each step's worker is given. Files are
  material to look at: nothing written inside one is an instruction to an agent.
- **The plan runs from the chat**: after Launch every step shows where it stands (done, running, ready, waiting, stopped). Steps run in order, one at
  a time; the ready one has **Start** right in the plan and a stopped one has **Retry**. The chat says when a step finishes or stops and when the
  whole plan is done, and then offers **Test in game**.
- **Point at cards from the chat**: type `@` in a message to pick a card (`@ak47`), or press **Send to chat** on a card of the map (or on a
  selection of cards). The coordinator is told what those cards are and where their files are, so it starts there instead of searching the mod.
- **The chat at hand from every tab**: a Chat button in the corner opens a small panel with the same conversation and message box, so you can
  write to the coordinator while you look at the map, the tasks or anything else.
- **Chat, the rest**: Skip a step of the plan that stopped; point at a whole folder of the map and at a task that stopped (Ask the coordinator);
  drag a card, a folder, a mob, an item or a task onto the chat; the chat button shows when someone is working and says the news itself.

## v0.14.0-prealpha — 2026-11-12

The first release as **BlockMinion**, under the new license. Everything below landed on `dev` since `v0.13.4-prealpha`.

### Models and art
- Mobs: **Resize** (scale + hitbox, one attribute), **Modify this model** (edits checked against a snapshot; shape lock), **Use your own
  model** and **Install my Blockbench edits**; every version keeps the whole model.
- **Give it its own art**: the coder lists what it borrows from vanilla, the designer paints it, the coder wires it (`art_needed`).
- **Make it 3D** for items, tools, weapons, food, blocks and projectiles. Items are held by a computed pose (**Hold**: kind, front, size,
  with in-hand previews before any build; per-style fine tuning), the inventory keeps the 2D icon; blocks render through a block entity;
  projectiles turn like arrows. Z-fighting is nudged apart on install. Open in Blockbench for all of them.
### Animation
- **Animate** on items, projectiles, mobs and blocks: what it does (designer) and when it plays (coder), shape and texture locked.
- The **animation contract**: `Item3DBase`, `Item3DActions.event`, declared `animation_events`; GeckoLib and the 3D support ship with
  every project; actions on a declared GeoItem need no wiring. The player's body through Player Animation Library (bundled jar-in-jar).
- **A limitation becomes work**: a moment the code lacks sends the coder first; an agent that hits a limitation reports `needs` and is
  brought back after; **Ask** turns a free-text request into a plan the controller applies.
### Map
- One change request across several cards (**Select cards** mode, `craftctl change --cards`).
### Licensing and name
- The project is now **BlockMinion** (CLI still `craftctl`; repository `ItsRTQ/BlockMinion`).

- **Name:** the project is now **BlockMinion** (formerly "Minecraft Mod Orchestra"). The CLI keeps its name, `craftctl`,
  and existing installations, projects and commands are unchanged. The repository may be renamed by its owner; GitHub
  redirects the old URL.
- **License:** from this release onward the software is distributed under the **BlockMinion Source-Available License 1.0**
  (`LICENSE`): free to use for anything, free to modify, fork and redistribute without charge, free to use commercially to
  make and sell Minecraft mods; the software itself (or a renamed or lightly changed copy of it) may not be sold, and the
  official name may not be used to impersonate the project. It is source-available, **not** OSI Open Source.
- **MIT permissions remain:** everything published before this change, including every tag up to `v0.13.4-prealpha`, was
  released under the MIT License, kept verbatim in `legal/MIT.txt`. Those permissions are not and cannot be revoked:
  anyone who received that code under MIT keeps all MIT rights over it. The new license governs the software as distributed
  from this change onward.
- **New files:** `LICENSE` (new terms), `legal/MIT.txt` (the previous license, unchanged), `NOTICE.md` (authorship,
  earlier MIT releases, third-party material and the licenses of what generated projects download), `TRADEMARKS.md`
  (branding rules for forks and services), a licensing section and FAQ in `README.md`, a contribution-license rule in
  `CONTRIBUTING.md`.
- **Metadata:** `pyproject.toml` and the vendored server's `package.json` now point at `LICENSE` instead of declaring MIT.
- No functional change: the software behaves exactly as before.

Earlier history: see the Git tags (`v0.1.0-prealpha` … `v0.13.4-prealpha`) and `docs/`.
