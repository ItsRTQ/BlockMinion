# Who owns the conversation and the work?

CHAT-04 records the design review at `48f23d4`. The [historical v1 contract](V1_DEFINITION.md) retains its original criteria.

## Run 2 · CHAT-01

**Retest follow-up.** Start chat stores the first idea locally. Send explicitly asks for one response from the displayed provider, with the possible charge shown beside the action. Drafts continue through SPEC and generated projects use the Coordinator. A retry is another deliberate decision. The local save endpoints remain available for drafts and older clients. Neither a saved turn nor a provider response approves implementation.

Claude Code can inspect attachments in a generated project's conversation. For Gemini CLI and Antigravity CLI the composer offers text only. When files are waiting, the creator can choose text only or return to a compatible provider. A compatible change plan can be prepared from chat. Each mediated design starts with a separate review of the target and cost limit.

Saving the idea, a clarification or a generated project's message is local. The creator explicitly requests a provider turn. The first SPEC task incorporates both procedures in one request. The Coordinator explores material choices, the Interpreter structures the agreed content. Questions and optional ideas stay visible in the transcript. A suggestion alone grants no implementation permission. The controller preserves the review step and invalidates superseded approvals. The budget limits execution independently of the requested mechanics.

The roles remain separate. The next design work covers scope controls, animated alternatives, an editable summary and a sample checkpoint. The rest of this document preserves the starting analysis and design decisions.

## One conversation from the first idea

**Combine Coordinator and Interpreter in the creator experience. Keep two internal responsibilities.** The [Coordinator](../src/mod_orchestra/chat.py#L28) explores the idea. The [Interpreter](../src/mod_orchestra/interpreter.py#L21) turns agreed choices into a draft specification. Their instructions currently disagree on expanding an idea. The [packaged skill](../src/mod_orchestra/resources/claude/skills/interpreter/SKILL.md#L12) also treats some supported content as unknown. Reconcile the two prompt sources before combining them. Preserve the `coordinator`, `interpreter` and `recipes` skills as distinct procedures.

The homepage accepts a plain idea. The controller supplies technical IDs and links the first message to the same project when reopened. The original [dispatch gate](../src/mod_orchestra/dispatch.py#L451) permits only SPEC before approval. Use that bounded path for initial clarification or explicitly authorize a read-only conversation task. Keep all source-changing tasks behind approval.

Ask only when a decision changes the result. Minimum keeps the requested scope. Medium offers one optional improvement. Custom explores alternatives. Keep spend controls separate. When two choices would help, show two labeled animated ships with keyboard access and a reduced-motion equivalent. Offer Both only for compatible choices and always allow free text. Preserve the answer and current draft across interruptions.

For “four classes with armor abilities”, ask whether equipment determines the class or modifies a permanent choice. Keep a suggested fifth class outside the approved plan. Show the chosen rule, the behavior when armor is removed, the first playable sample and remaining classes in one editable summary. Any edit to the approved summary invalidates approval and requires fresh confirmation. Show blockers and the next decision in plain language without asking the creator to select agents.

## Internal decisions

| Decision | Evidence and retained skills | Risk and control |
|---|---|---|
| Combine Planner and Scrum Master into one planning pass. | [Planner](../src/mod_orchestra/resources/claude/skills/planner/SKILL.md#L12) defines playable slices. [Scrum Master](../src/mod_orchestra/resources/claude/skills/scrum-master/SKILL.md#L12) adds dependencies and ownership. Keep both procedures. | A short plan can lose requirements. Preserve every objective and stable step ID, owner, dependencies and acceptance checks. Validate the graph and split batches instead of [silently cutting steps](../src/mod_orchestra/chat.py#L245). The controller schedules work and pauses after the sample for user acceptance. |
| Share one evidence request format for Researcher and Investigator. Keep separate execution permissions. | [Researcher](../src/mod_orchestra/research.py#L28) gathers external references. [Investigator](../src/mod_orchestra/resources/claude/agents/investigator.md#L12) inspects local files. Retain both skills with explicit source selection. | Combining unrestricted web and workspace access risks disclosing project data. Use local read-only evidence first. Send only authorized context externally. Return paths and lines or URLs, version, date, uncertainty and relevance. Never run downloaded code or a baseline build as part of investigation. |
| Assign Release packaging to the controller and independent review to QA. | Preserve [release checks](../src/mod_orchestra/resources/claude/agents/release.md#L12) for manifest, dependencies, licensing and hashes, plus [QA evidence](../src/mod_orchestra/resources/claude/agents/qa.md#L12). Reuse [revision-specific evidence](../src/mod_orchestra/evidence.py#L47). | QA cannot self-approve or launch a server directly. The controller checks the selected revision, prepares its JAR and installation guide and exposes gaps. Keep update and rollback evidence separate under the [update contract](UPDATE_COMPATIBILITY.md). Publishing requires a separate user decision. |
| Keep World Builder optional. | Use the [generator](../src/mod_orchestra/gear.py#L120) and the coder's [worldgen skill selection](../src/mod_orchestra/skillset.py#L51) for routine requests. Reserve the [specialist](../src/mod_orchestra/resources/claude/agents/world-builder.md#L13) for custom placement, multi-piece structures or dimensions. | Route by complexity and explicitly record the assignment. Remove direct build instructions before activating it automatically. Require seed, coordinates and observations in isolated worlds. [Registry checks](../src/mod_orchestra/gametest_gen.py#L51) alone cannot establish actual generation. |

Keep Coder, Designer and Debugger specialized. The controller owns task state, retries, evidence and approval checks. Agent text and provider settings never confer permission. The user reviews the project and toolchain and authorizes each build once. Server runs, game launches and consequential replacements require their own explicit permissions under the [project rules](../AGENTS.md#L11).

## Run 2 handoff

1. **Conversation → plan.** Persist the original request, project and draft IDs, selected scope, answers, assumptions, declined options, approved summary revision, acceptance criteria and sample boundary. Validate the game design in every scope, including vanilla XP, anvil, grindstone, enchanting table, balance and exploits where applicable.
2. **Plan → controller.** Check every approved objective maps to a step, every dependency resolves and no optional proposal leaked in. Carry source revision, affected content IDs, permissions needed and evidence expected. Reject stale approvals. Continue automatically inside the approved stage. Resume after a user decision without duplicating completed work.
3. **Workers → controller → creator.** Return step ID, status, changed files, checks, evidence pointers, unresolved risks and the next decision. Distinguish generated, built, server-tested, played and visually verified results. Retain existing role names in historical records.
4. **Acceptance checks for the next run.** Compare the three scopes from the same prompt. Reopen before approval and confirm no source changes. Exercise a nine-step plan, reject the sample and confirm expansion stops. Check local-only investigation, unauthorized build attempts and stale packaging are blocked. Record actual outcomes separately when authorized.
