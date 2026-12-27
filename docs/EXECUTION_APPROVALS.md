# Execution approvals · AUTO-02

This document grants no permissions. [Project rules](../AGENTS.md#safety-and-evidence) apply to every entry point. A project, a chat message, a specification approval and an agent budget each have a different purpose. None grants permission to execute the project.

## Run 2 enforcement

In the project header, **Test** offers build review when the current mod needs a build. **Build** and **Rebuild** also offer this review independently. **Review build** returns to a pending request. **Approve and build** grants and starts one attempt. In Activity, **Allow once** grants permission only. **Run build** in the header or **Run trusted build** in Activity spends that grant. Refreshing or returning to the project never starts a job. After a failed attempt, review the error and make a fresh decision. **Test** still requires a separate **Open the game** confirmation.

The [controller](../src/mod_orchestra/build.py) recomputes reviewed inputs at execution. The [execution lock](../src/mod_orchestra/execution.py) covers separate UI and CLI processes. Consumption is conditional and single use. Stale requests disappear from guidance. A stopped controller or an uncertain process outcome requires reconciliation before retry. Confirm that all descendants have stopped. Reconciliation invalidates outstanding grants without executing anything.

Consuming a build grant invalidates competing pending and granted build requests for that project in the same transaction. A second tab cannot reuse its earlier review to retry the attempt. Requests for a different project are independent.

**Review changes** lists discrepancies that prevent a build. **Check again** reloads the project state without accepting any changes. Once the inputs pass validation, the normal one-use review still applies. A project-root `.gradle` directory used for caches does not authorize changes to scripts, wrapper files, initialization settings or linked paths.

Autopilot stops at user decisions, including after a repair. A worker cannot grant approval. The controller restricts Claude tools and checks the requested role and the selected provider's capabilities before leasing work. The selected provider remains unchanged.

The server and GameTest requests require explicit EULA acknowledgement. A client request covers one isolated launch. Loom uses development classes and resources bound to the approved build. Package downloads the distribution JAR. These operations have distinct evidence. The run uses recording doubles and synthetic outputs only. OS-level sandboxing, actual Loom execution and game verification are outside this check.

Restore invalidates unspent decisions and the selected update pair. Observations require the release the creator saw. Rebuilding opens a new observation window, even for the same source. An untouched initial placeholder can be part of the reviewed version. A requested model edit remains pending until resolved. Changes to build scripts or wrapper settings beyond the supported mod version edit need separate isolated review. This can affect projects that add their first GeckoLib dependency after generation.

Designers can deliver supported pixel data for controller encoding. The designer controls shapes, UVs, color, surface details, movement and timing. The controller never runs a worker's arbitrary script to produce a texture.

### Restricted providers and 3D design

Send authorizes one consultation with the provider displayed beside the composer. A local save, page refresh, provider change or uncertain network result cannot authorize another consultation. Existing attachments require a capable provider or an explicit text-only choice. An unavailable runtime cannot silently fall back to another provider.

For supported designer plans, Launch prepares the steps. Start design authorizes one reviewed session. The selected runtime receives a text description of the model, including geometry and bounded color samples by region for skin edits. The controller omits transparent pixels from color samples. It retains the PNG and original files locally. Changing the underlying model invalidates an unstarted texture request. A creator needs to inspect the preview for changes to shading or adjacent details. A build is required later for Test and Package.

Gemini CLI and Antigravity CLI keep their saved selection and per-role models. The [adapters](../src/mod_orchestra/provider.py) support text-only SPEC, CHAT, ASK and PLAN. For eligible 3D tasks the same restrictions apply. Each call gets a fresh temporary directory, a prompt on stdin and no project tools. Named attachments and arbitrary paths cannot be opened. No provider receives extra access for this workflow.

- [Gemini CLI plan mode](https://geminicli.com/docs/cli/plan-mode/) uses [system configuration](https://geminicli.com/docs/reference/configuration/) with a tool allowlist containing no real tools, explicit exclusions and disabled hooks, MCP, skills and extensions.
- [Antigravity headless mode](https://antigravity.google/docs/cli/headless/) uses a private session with [CLI flags](https://antigravity.google/docs/cli/reference/) and [denials](https://antigravity.google/docs/permissions/?tab=cli) for commands, file access, URLs and MCP. [Global hooks, MCP configuration or plugins](https://antigravity.google/docs/settings/?tab=cli) that cannot be isolated block dispatch. An older CLI without the required flags must fail without a less restricted retry.

The [designer bridge](../src/mod_orchestra/design_bridge.py) accepts typed proposals for one assigned model. It runs the bundled Blockbench MCP over stdio against a private candidate. The designer receives scene data, validation findings, a sampled silhouette and colors, and a motion sample for animated work. The model may correct the proposal or explicitly finish a reviewed candidate. A return code alone cannot finish the task. The [file boundary](../src/mod_orchestra/design_assets.py) checks the assigned paths, links, sizes, prior assets, checkpoints and actual exports before the ordinary installer receives them. Failure restores tracked model and wiring files. This is application-level isolation. It does not sandbox the operating system or provide crash recovery for arbitrary disk failures.

| Selected runtime | Available through the designer | Separate work |
|---|---|---|
| Gemini CLI or Antigravity CLI | Manual 3D sessions for an assigned mob, item, block, projectile or armor model. Existing GeckoLib clips can be edited on the assigned model. | Antigravity can propose code through a separate chat plan review. Direct file inspection, combined player-body animations and general-purpose art require a capable runtime selected by the creator. |
| Claude Code | Its existing designer uses the scoped Blockbench MCP. Its coder keeps project editing tools and receives no designer MCP. | Controller approvals still apply to every build and game launch. |

**Launch an Antigravity coding plan.** Launch or Resume authorizes one invocation per remaining approved coding step, up to the displayed limit (maximum 12). Each invocation sends the task and all eligible tracked mod Java and JSON files (up to 384 KiB of source) with relative paths to Google. This can include approved changes made earlier in the run. Attachments stay local. The CLI retains its command, file, URL and MCP restrictions. Quota or charges may apply. An invocation count cannot predict billable requests or cost. Review generated code before approving a build.

**Vanilla tags.** A reviewed coding step can add this mod’s own entries to supported Minecraft tags. For example, an item can opt into durability enchantments. The local controller preserves existing entries and rejects replacement requests, untracked collisions and direct edits to vanilla files. A successful merge verifies the resource edit. Test the enchantment in Minecraft before relying on its in-game behavior.

**Fabric hooks.** Ordinary steps start without permission to change Minecraft at startup. When the provider requests a special change, review the gameplay reason and affected step. You may pause instead. Granting permission authorizes the requested scope for that step only. A request that produced no edits still used an invocation. Continuing with permission requires another invocation. Retries require fresh consent. Existing hooks remain installed.

If a previous version stopped at “Invalid explanation for changing Minecraft behavior,” reopen the saved plan and check the completed step count. **Retry and continue** requests a new response for the first unfinished step. It may consume quota. If permission is requested, review the new explanation before continuing. Completed steps stay complete.

BlockMinion manages registration locally. File and registration checks cannot verify what Java code will do. Hooks can conflict with other mods or cause startup failures. Inspect the changes before approving a build, then test with isolated saves. No coding review grants permission to build or start Minecraft.

**Confirm one design session.** Select the provider under Settings & environment. In a generated project with an initial mob, select Review 3D design in chat or Activity. Check the target, provider and effective designer model. Start design allows up to four potentially billed text calls, including the final review. Cost remains unknown. An older confirmation cannot authorize a different brief, provider, model or retry. Autopilot cannot select one of these mediated tasks for the creator. Check the preview under More → Features → Mobs. Adding a new mob to generated code can require a coder first.

**Detection.** The adapters use `CRAFTCTL_GEMINI_BIN` or `CRAFTCTL_AGY_BIN` when configured, otherwise `gemini` or `agy` on the app process PATH. A broken override blocks that runtime. The controller does not switch to Claude automatically. The bundled MCP requires Node.js 20+ and does not require the desktop Blockbench application. Authentication and support for the required CLI flags are separate checks.

The [HTTP tests](../tests/test_ui_api.py), [dispatch tests](../tests/test_design_dispatch.py) and [bridge tests](../tests/test_design_bridge.py) simulate CLI responses and exercise the real bundled server locally. They establish neither live provider behavior nor artistic quality, login or support for restricted mode in a particular installed build.

## Required decisions

Only the creator can grant a request. The controller presents it in the page, checks it again immediately before execution, consumes it atomically and records the outcome. A decline leaves the conversation and draft available. An approval never covers a different row or a second attempt.

| Action | What the creator reviews | Conditions and scope of one decision | Evidence and recovery |
|---|---|---|---|
| Save an idea or clarification | Text and selected project | Local draft only. No external call, approval or generated mod source. | Reopen the saved conversation. Preserve unsent text on failure. |
| Ask the Interpreter | Project, request and selected provider | Explicit dispatch of the initial SPEC task. No implicit approval to generate, build or launch. | Show actual questions, result or failure. Resume the same task. |
| Start a mediated 3D design | Assigned model, provider, effective model and maximum number of calls | One explicit session, up to four text calls. The controller owns all MCP operations. | Inspect the local preview and exports. Replace stale animation requests with a current snapshot. A retry requires fresh consent. |
| Generate | Agreed spec and target workspace | Approve the current spec. Invalidate approval on edits. Require an empty safe destination. | Record source manifest. On conflict stop and preserve files. |
| Build | Project path, source revision and changes, build scripts, wrapper and checksum, JDK, Gradle, Loom, profile, dependencies and potential downloads | One grant per reviewed build, including a rebuild after repair. Explain that Gradle executes unsandboxed code. External plugins and setup require their own approval and isolation. | Record manifest, exit, log and artifact hash. A failed attempt spends its grant. Repair and request a fresh review. |
| GameTests | Current successful build, tests, isolated test server and EULA handling | Separate grant for one test run in a disposable project test directory. Block stale inputs, absent isolation or unacknowledged EULA writes. | Attach fresh JUnit results and logs. Missing or empty results cannot prove success. |
| Dedicated server | Current successful build, isolated save, config, network exposure, EULA and stop policy | One explicit grant for one isolated local boot and shutdown. Never use normal saves or a live server. | Record readiness, loaded mod and errors. Stop on timeout and verify termination before requesting a retry. |
| Prepare game files | Current project, source, revision, verified JAR, wrapper, toolchain, isolated cache and fixed Loom task with Fabric runtime resolution | Require a fresh one-use online decision, including after an older assets-only approval. Explain that unsandboxed Gradle project and plugin code can contact repositories and cache executable libraries. This grants no client, server, rebuild or general command permission. | Recheck the release, assets and launch libraries after preparation. A failed attempt needs fresh permission. Success returns to Test without starting Minecraft. |
| Client | Current successful build, exact mod, isolated instance and test save | One explicit launch grant with offline Gradle. Block stale, failed or unbuilt revisions and unsafe paths, including indirect paths to normal saves. No implicit build or online preparation permission. | Keep launch log separate from observations. Only the creator confirms gameplay and appearance. |

If a launch task would rebuild changed sources, return to build review first. Relate each grant to the immutable project identity, resolved workspace, operation and arguments, source manifest, reviewed toolchain and profile, artifact when applicable, and isolated target. Store who decided, the expiry, consumption and failure reason. A missing prerequisite detected **before** consumption may be retried only while the same inputs and unexpired grant still match. If the outcome is uncertain after a crash, reconcile the running process and require a new decision before starting again.

## Gaps found on the dev baseline

- [The store](../src/mod_orchestra/state.py) already checks project, kind, digest, state and expiry in a conditional update. [Build](../src/mod_orchestra/build.py) binds root, task and profile. A newly accepted manifest or toolchain change can leave those three values unchanged. Revalidate the exact reviewed inputs under the execution lock.
- [Autopilot](../src/mod_orchestra/dispatch.py) defaults its gates to off, but an enabled policy can approve the spec and generate without a fresh review of the displayed revision. Other enabled gates call `decide_approval(..., True)` for builds, tests and smoke runs, including rebuilds. A persistent setting cannot represent the creator's one-use decision. Pause at these gates even in automated plans.
- [Coder instructions](../src/mod_orchestra/modmap.py), [World Builder](../src/mod_orchestra/resources/claude/agents/world-builder.md) and [runtime settings](../src/mod_orchestra/provider.py) permit direct Gradle calls. Claude's guard is not shared by every runtime. Move execution behind controller checks. Fail closed for a worker that cannot be restricted. Review every adapter and both prompt copies before claiming enforcement.
- [GameTests](../src/mod_orchestra/gametest.py) describe “no EULA” but write `eula=true`. [Server smoke](../src/mod_orchestra/smoke.py) discloses that write. Both request paths check successful build status, while execution accepts broader buildable states. Check current evidence and isolation again at execution. A project-local run directory alone does not establish isolation.
- The [client](../src/mod_orchestra/smoke.py) accepts buildable states without a consumed grant. A page confirmation and a completed chat plan are insufficient. Require the same checks through UI, HTTP and CLI. Keep a failed or stale version unavailable even if an old JAR still exists.

## Regression checks

The [recording fixture](../tests/release_fixture.py) supplies inert Java metadata and synthetic build outputs. See the [controller cases](../tests/test_execution_approvals.py), [HTTP checks](../tests/test_ui_api.py), [UI permissions](../tests/ui/release.test.mjs) and [planning adapters](../tests/test_gemini_provider.py). Live toolchain and provider compatibility still require separately authorized tests.

Use temporary stores, project fixtures and a recording process stub. Check calls made, stored decisions and evidence, including on replay. No game or live provider is needed for these checks.

1. Start with the [one-use test](../tests/test_workflow.py), [missing launcher case](../tests/test_round1_fixes.py) and [expiry guidance](../tests/test_ui_api.py). Race two submissions for one grant. At most one may enter the runner. Reject denied, expired, reused, cross-project and wrong-operation grants.
2. Change one reviewed input at a time, including an accepted source change, wrapper, Java selection, artifact or save path. Require a new review even if the project still has the same ID. Test symlinks and Windows junctions. Leave a sentinel outside the isolated root untouched.
3. Revisit [automatic rebuilds and client tests](../tests/test_repair_loop.py) and [direct Gradle allowances](../tests/test_claude_code_config.py). Exercise each runtime with simulated requests. Assert zero launches without the corresponding user decision, including after repair, restart and cancellation.
4. Exercise each row through the UI and direct controller entry points. Verify cancellation, spinner recovery, retry, stale-state explanations, separate EULA acknowledgement, timeout and fresh reports. Preserve messages and the last good version. Document any remaining gaps before closing AUTO-02.
