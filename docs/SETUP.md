# Setup — from a clean machine to a verified mod

This is the document v1 criterion 8 is tested against: a person who is not the author follows **only** this
page on a clean Windows 11 machine (or a fresh user account) and reaches a built, verified mod. Every step
says what to type and what you should see. If something here is wrong, that is a bug: note the step and tell us.

Linux and macOS work the same way (pushes to `dev` test Python on Ubuntu); commands differ only where marked.

## 0. What you need and why

| Tool | Needed for | Version |
|---|---|---|
| **Python** | the controller itself (`craftctl`) | 3.11 or 3.12 |
| **Git** | getting the code and updates | any recent |
| **JDK 25** | building mods (Gradle 9.7.1 runs on it; mods compile for Java 21) | 25 |
| **Claude Code** | every agent run (interpreter, coder, designer, debugger). Uses **your** Claude login; no API key | current |
| **Gemini CLI** (optional) | alternative agent runtime for every role (`CRAFTCTL_PROVIDER=gemini-cli`). Uses **your** Google login | current |
| **Node.js** | the designer worker's Blockbench MCP (vendored, zero dependencies, runs on Node) | 22 LTS |
| Blockbench | optional: open/edit the `.bbmodel` files the designer makes (install the *GeckoLib Animation Utils* plugin inside Blockbench) | current |
| Minecraft | **not** needed to generate or build. `run-client` launches an isolated dev client through Gradle; a Minecraft account is only needed if you want to log in there | — |

Nothing is downloaded by `craftctl` itself except what Gradle fetches for a project (Minecraft, Fabric, GeckoLib, from their official Maven repositories, hash-checked by Gradle) and the Gradle distribution (pinned SHA-256 in `gradle-wrapper.properties`).

## 1. Install the tools (Windows 11)

1. **Python 3.12** from https://www.python.org/downloads/windows/ (the installer, not the Microsoft Store). Tick *Add python.exe to PATH*.
   Then disable the Store aliases, or they will shadow every virtualenv: Settings → Apps → Advanced app settings → *App execution aliases* → turn off `python.exe` and `python3.exe`.
2. **Git** from https://git-scm.com/download/win (defaults are fine; it installs Git Bash, which this guide uses for commands).
3. **JDK 25** from https://adoptium.net (Temurin 25, MSI). Let the installer set `JAVA_HOME`. Check in a new terminal: `java -version` → `openjdk version "25…"`.
4. **Node.js 22 LTS** from https://nodejs.org (MSI). Check: `node --version` → `v22…`. (Compare the installer's SHA-256 with the site's `SHASUMS256.txt` if you want to verify it.)
5. **Claude Code** (native Windows): in PowerShell `irm https://claude.ai/install.ps1 | iex`, then open a new terminal and run `claude` once to log in. Check: `claude --version`.
   If `claude` is not on your PATH, `craftctl` can be pointed at it: `set CRAFTCTL_CLAUDE_BIN=C:\Users\<you>\.local\bin\claude.exe`.
6. Optional: **Blockbench** from https://www.blockbench.net, then File → Plugins → install *GeckoLib Animation Utils*.

Linux/macOS: the same tools from your package manager (`python3.12`, `git`, Temurin 25, `node` 22) and Claude Code via `curl -fsSL https://claude.ai/install.sh | bash`.

## 2. Install craftctl

In **Git Bash** (Windows) or a terminal (Linux/macOS):

```bash
git clone https://github.com/ItsRTQ/BlockMinion.git
cd BlockMinion
python -m venv .venv
source .venv/Scripts/activate          # Linux/macOS: source .venv/bin/activate
python -m pip install -e .
python -m mod_orchestra.cli doctor
```

`doctor` prints JSON. What you want to see:

- `"java": {"compatible": true, …}` — JDK 25 found.
- `"wrapper": {"ok": true}` — the shipped Gradle wrapper matches its recorded hashes.
- `"node": {"executable": "…node…"}` and `"claude_code": {"executable": "…claude…"}` — both found.
- `"schema": {"version": N, "current": N}` — the local database is created and up to date.

If `which python` points at `…/WindowsApps/python.exe` even with `(.venv)` in the prompt, the Store aliases are still on (step 1.1). Until you fix that, use `python -m mod_orchestra.cli …` everywhere this guide says `craftctl` — they are the same program.

**Where things live:** everything the controller creates goes under `~/.minecraft-mod-orchestra/` (`state.sqlite`, `projects/<mod_id>/`, `logs/`). The repo stays clean. To start over, delete that folder.

## 3. First mod, from the UI (recommended)

```bash
python -m blockminion ui
```

It prints a `http://127.0.0.1:8765/#<token>` link; open it in your browser (the token is the only way in; the server listens on localhost only).

1. Enter a **Mod Name** and an idea such as “a sky crystal and a block made of nine crystals”. **Start chat** saves your draft locally. The ID and Java package are automatic.
2. Request a plan when ready. Calls to your selected provider can use quota. Answer any questions, review and approve the spec, then generate the source. Finish pending edits before building. For a project you already generated, open it from the project list and continue below.
3. Choose **Test** in the project header. If a build is needed, check the project, version, revision and tools. Expand **Paths, dependencies and checksums** for the full review. Gradle runs code without a sandbox, can download dependencies and replaces previous outputs. Choose **Approve and build** only if you trust those inputs. Use **Build** or **Rebuild** separately to stop after preparing the JAR.
4. **Review build** resumes a pending request. If you already granted permission in Activity, choose **Run build**. After a failure, **Review error** explains what happened. A retry needs a fresh approval.
5. **Test** offers a separate game review once the build is current. **Open the game** launches the isolated client once. Check what changed in the game. Use **More → Verification** to record what you observed. **Package** downloads the current JAR.

If the header shows **Review changes**, open it to see what blocked the build. Keep a separate copy of your edits and compare unexpected changes with a trusted backup. Avoid following links or running unfamiliar scripts. **Check again** refreshes the checks after you resolve the issue. It does not approve files or start a build. A normal `.gradle` cache directory can stay in place.

Each Test uses a separate game directory. Finish Minecraft’s welcome screen and quit normally to carry the supported accessibility choices into the next test of that project. You can revisit them in Minecraft’s **Options → Accessibility Settings**. Normal Minecraft saves stay separate.

### Change a plan before you start

1. Choose **Edit plan**. Describe what to include, what to leave out, what you want to try first and how you’ll know it works. If the plan lists several outcomes, uncheck any you want to save for later.
2. Choose **Save edits** to keep the changes locally. In an existing mod, **Send edits** asks the Coordinator for a revision. Sending a message in chat also includes your saved edits. To keep your original plan, choose **Discard edits** before sending. For a new mod, use **Plan my mod** to request a fresh proposal. Provider calls may use quota.
3. Read the revised plan and check your exclusions. Choose **Approve revision** for an existing mod or **Approve plan** for a new one. You still decide when to launch or generate.

### Change gear in an update draft

With a current build and no pending plan, choose **Edit gear** in Chat. Try “Increase the durability of all shields by 20%” or “Increase the damage of the Ovis Sword by 2” using an item in your mod. **Compare** reads the current values locally. If needed, BlockMinion offers to create an update draft first.

Check the before and after values, uncheck anything you want to leave alone, then choose **Apply to draft**. The change covers only those pieces. Choose **Test** to try the updated mod. For gear with custom behavior, check whether changing durability also affects an ability. This editor supports recognized tools and shields. You can discuss other changes with the Coordinator.

### Older generated mobs

If a generated mob reports a missing data fixer at startup, open **More → Features → Mobs**. Use **Fix startup warning** when available, check the selected mob and confirm. Then choose **Test** to review the updated build. The repair keeps the mob’s ID. Custom registrations need individual review.

### If Minecraft needs game files

1. If **Prepare game files** appears, BlockMinion detected missing game files before launch or recognized an offline download failure. Open the review. Check the project, version, build and tools. Declining leaves the game closed.
2. **Allow once and prepare** permits a single online Gradle operation. Project and plugin code run without a sandbox. Gradle may contact Minecraft services and dependency repositories, use bandwidth and write to the project's isolated cache. Only proceed if you trust the project and tools.
3. Wait for **Preparing Minecraft…** to finish. After success, choose **Test** and review **Open the game** separately. Starting the client uses offline Gradle. Preparation does not launch Minecraft, regenerate your mod or request another design.
4. **Starting Minecraft…** means startup is in progress. Check that a window opens and the expected content appears before recording your observation. If startup fails, review the project message and Activity. A different failure may need a different remedy. A failed attempt spends its permission.

Where to find things afterwards: the mod's JAR is `~/.minecraft-mod-orchestra/projects/<mod_id>/build/libs/<mod_id>-1.0.0.jar`; the editable Blockbench models are in `…/projects/<mod_id>/models/`.

## 4. Developer commands for an existing generated project

Review each request before granting it. Replace the sample IDs with the corresponding one-use IDs. Only request a client launch after the build succeeds.

```bash
python -m blockminion request-build sky_crystals
python -m blockminion decide BUILD_ID grant
python -m blockminion build sky_crystals --approval-id BUILD_ID
python -m blockminion request-client sky_crystals
python -m blockminion decide CLIENT_ID grant
python -m blockminion run-client sky_crystals --approval-id CLIENT_ID
```

The `items: …; blocks: …; mobs: …; tab: …` grammar skips the interpreter; free text goes through it. Before generation you can shape the spec with `craftctl add-recipe / add-drop / add-material / add-food / add-mob / set-tab`; after generation the same things are added through the UI (a coder registers them).

## 5. Keeping up to date

```bash
cd BlockMinion && git checkout prod && git pull
python -m pip install -e .
```

`prod` holds tagged releases (`vX.Y.Z-prealpha`); `dev` is integration. The local database migrates itself on the next command (a backup `state.sqlite.bak-v<N>` is written first). Existing projects keep working; the UI tells you if a project needs a rebuild after an update.

## 6. Things that went wrong for us (so they don't for you)

- **`(.venv)` in the prompt but commands use the Store Python** → step 1.1 (aliases). Symptom: `ModuleNotFoundError: mod_orchestra`.
- **`Embedded Gradle wrapper gradlew hash … != recorded`** → a checkout converted `gradlew` to CRLF. Run `git add --renormalize . && git checkout -- .` once.
- **First build takes minutes** → Gradle downloads Minecraft, Fabric and GeckoLib once per machine; later builds take seconds.
- **`claude` not found when dispatching** → step 1.5, or set `CRAFTCTL_CLAUDE_BIN`.
- **Designer run fails with "node not found"** → step 1.4; `doctor` shows it under `node`.
- **Port 8765 busy** → `craftctl ui --port 8766`.
- **Something looks stuck in the UI** → every long action shows in **Now** with a spinner; the **Activity** tab shows each worker's live log. If a build or smoke failed, Now offers the repair; if an approval expired, Now re-offers the request.
- **Deleting a test project** → header → *Delete project* (type DELETE). It removes the folder too if you leave the box ticked.

## 7. Agent runtime

Agents run through **Claude Code** by default (`claude -p`, headless; your Claude login or `ANTHROPIC_API_KEY`), on Windows, Linux or macOS — the controller must be able to start `claude` as a local process, so Claude Code inside WSL does not work with a Windows controller.

A mob's **body plan** (quadruped, biped, bird, fish, serpent, insect) picks the base rig its model starts from; the interpreter chooses it from the creature, and `craftctl set-body-plan <project> --plan biped [--mobs a b]` changes it afterwards (before generate; the spec returns to DRAFT and needs approving again).

**Gemini CLI** is the alternative runtime: install it, run `gemini` once to log in with your Google account, then pick it under *Environment → Agent runtime* in the UI (saved on this machine, used by every role and by the CLI), or set `CRAFTCTL_PROVIDER=gemini-cli`, or pass `--provider gemini-cli` to one `craftctl dispatch` / `orchestrate` call. Precedence: `--provider` > the UI choice > `CRAFTCTL_PROVIDER` > Claude Code.

**Antigravity CLI** (`agy`). Sign in using the [Google CLI](https://antigravity.google/docs/cli/headless/) and select it under *Environment → Agent runtime*. Set `CRAFTCTL_AGY_BIN` for a binary outside PATH or `CRAFTCTL_AGY_MODEL` for an available model. BlockMinion runs restricted text sessions. See [execution approvals](EXECUTION_APPROVALS.md#restricted-providers-and-3d-design) for provider restrictions, data shared with Google and per-plan limits.

## 8. Security model in one paragraph

Agents (Claude Code workers) only ever edit files inside the project's workspace and can call a small set of read/validate tools; they cannot approve a spec, grant a build, run the game, or record evidence — those are yours, from the UI or CLI, or pre-authorised per project in *Autopilot permissions*. Builds run through a process broker with a minimal environment and timeouts; the dedicated-server smoke runs in the project's isolated `run/` folder. Nothing phones home; the UI is localhost-only with a per-process token. Details: `docs/SECURITY.md`, `docs/ARCHITECTURE.md`.
