# Contributing

Contributions should advance an evidence-based, local-first Minecraft Java modding workflow. Keep changes small and scoped to the current milestone in `docs/DEVELOPMENT_PATH.md`.

1. Open a discussion/issue for new providers, dependency changes, security-sensitive actions or version migrations. Include exact Minecraft, Fabric, Java and GeckoLib versions where relevant.
2. Add tests for new deterministic controller or parsing features. Before pushing a feature, pass `python scripts/run_tests_ci.py` from the repository root and `npm run test:ci` from `tests/ui`.
3. Never mark a generated source tree as game-tested without an actual Minecraft instance and reproducible evidence. Include build logs, client/dedicated server checks and screenshots when appropriate.
4. Do not bundle proprietary Minecraft game assets or external MCP/plugin source without license audit. Keep third-party providers optional by default.
5. Do not add unapproved auto-installation, unrestricted file writes, shell execution from MCP, cloud uploads or publishing actions. See `docs/SECURITY.md`.
6. Keep the root CLAUDE instructions and agent skill responsibilities consistent with implemented tools. Agent prompts are not a security mechanism.

Please include a summary, affected files, checks run, failure cases and any user-visible security/compatibility changes in your pull request.

Feature pushes and pull requests trigger no CI. After each push or merge to `dev`, verify both **Dev Python** jobs (Ubuntu, Python 3.11 and 3.12) for the pushed commit. Merge only with explicit RTQ authorization and use `--no-ff`.

## Release checks

Apply these checks to both direct merges and same-repository pull requests from `dev` to `prod`. The workflow only validates a candidate. RTQ must explicitly authorize each promotion and each tag separately.

For the first promotion, use a direct merge. The old workflow on `prod` may still apply until that promotion lands. Dispatch release CI only on `dev`.

1. Fetch from `origin` and record the full SHAs of `origin/dev` (candidate) and `origin/prod` (base). In GitHub Actions, select **CI** (`.github/workflows/ci.yml`), choose **Run workflow**, select **dev** and start the run.
2. Verify that the successful run belongs to this repository and workflow, uses `workflow_dispatch` on `refs/heads/dev`, and has the exact full candidate SHA. Check the SHA logged by preflight. Require preflight and all nine results to pass, with none skipped or cancelled: four Python jobs, UI, Fabric build, generated build, kitchen sink and Blockbench oracle.
3. Immediately before promotion, fetch again. Require `origin/dev` to still equal the validated SHA and `origin/prod` to match the recorded base SHA. For a PR, also verify the same repository, base `prod`, head `dev` and exact head SHA. Before publishing either merge, preview the merge of the candidate into the recorded base. Require a conflict-free result with a tree identical to the validated candidate tree. Stop on conflicts, tree differences or drift. Reconcile changes on `dev` and revalidate before proceeding.
4. Merge the validated SHA into current `prod` with `--no-ff`. For a PR, use a merge commit with the expected head pinned to that SHA. Fetch and verify the resulting `origin/prod` tree against the candidate after either path. Stop on any mismatch and report it before tagging.

## License of contributions

By submitting a contribution you agree that it is licensed under the project's `LICENSE` (section 6): it stays yours, it is
licensed to the project and to every recipient under those terms, and the copyright holder may license it under other terms
as part of the software. If you cannot agree to that for a particular contribution, say so when you submit it, and it will
not be merged under those terms. Do not submit code you do not have the right to license this way, and do not bundle
third-party code without its license and a line in `NOTICE.md`.
