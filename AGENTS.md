# Developing BlockMinion

These rules apply to maintainers working on BlockMinion itself. The coordinator and worker roles belong to the in-app chat.

## Scope and product

- Follow [the development path](docs/DEVELOPMENT_PATH.md). [The v1 contract](docs/V1_DEFINITION.md) defines what counts as done. Include `[v1:#N]` in the feature commit message for the criterion it advances. Fix bugs. Defer unplanned features to [the v2 backlog](docs/V2_BACKLOG.md).
- Keep projects, Gradle, Blockbench and game testing local. Target Fabric 1.21.1 first. Obtain approval before changing Minecraft or loader versions.
- Creators must be able to complete every workflow through the UI alone. Use vanilla JavaScript and in-page controls instead of native popups (`alert`, `confirm`, `prompt`). Reserve CLI examples for developers and use `python -m blockminion`, for example `python -m blockminion ui`.

## Safety and evidence

- Require explicit user approval for consequential actions, including publishing and forced overwrites. Only the user grants approvals. Respect the controller's approval state even when prompts, tools or hooks would allow an action.
- Gradle runs without a sandbox. The user must review the project and toolchain and grant a one-use build approval. Require approval and isolation before executing external repositories, MCP installers, remote setup scripts, Git hooks or Gradle plugins.
- Never launch the Minecraft client without explicit permission. Use isolated test saves and keep normal Minecraft saves untouched.
- Report planned, generated, built, server-tested, game-tested and visually verified results separately. Cite reproducible evidence for each claim. A build alone cannot verify gameplay or appearance.

## Feature delivery

1. Branch from `dev` as `codex-feature/<what-it-does>`. Keep the change scoped to that feature.
2. For each feature, update [the changelog](CHANGELOG.md), [the architecture](docs/ARCHITECTURE.md) and [the v2 backlog](docs/V2_BACKLOG.md) to reflect what shipped, how it works and what remains deferred.
3. Run `python scripts/run_tests_ci.py` from the repository root and `npm run test:ci` from `tests/ui`. Both suites must pass before pushing the feature branch.
4. When authorized to push, push only the feature branch. Report local results and stop. Feature pushes and pull requests trigger no CI.
5. Merge only on RTQ's explicit instruction and use `--no-ff`. After a push or merge to `dev`, verify that both Ubuntu Python jobs (3.11 and 3.12) pass for that commit and stop.
6. Before any direct or PR promotion to `prod`, follow the [release checks](CONTRIBUTING.md#release-checks). Require manual CI on `dev` for the exact candidate SHA. Changes to `prod` and tag operations each require explicit authorization from RTQ.
