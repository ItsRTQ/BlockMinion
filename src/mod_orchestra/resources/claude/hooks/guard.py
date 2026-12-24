#!/usr/bin/env python3
"""PreToolUse guard for BlockMinion (Claude Code hook; runs on Windows and POSIX).

Reads the hook JSON on stdin. Exit 2 blocks the tool call and sends the message to Claude.
Blocks:
  - USER-ONLY craftctl operations (approval gates must be the human's action)
  - git push / force / reset --hard (the user merges and releases)
  - Write/Edit outside knowledge/ for the researcher role
"""
import json
import re
import sys

USER_ONLY = r"(?:craftctl|mod_orchestra\.cli|-m\s+blockminion)\s+(approve-spec|request-build|request-client|reconcile-execution|decide|build|evidence|delete|release|new|requeue|add-task|dispatch|orchestrate|autopilot|accept-changes|break|server-smoke|request-smoke|add-recipe|remove-recipe|add-drop|add-feature|add-sound|add-ore|remove-ore|set-variants|add-enchantment|add-structure|add-biome|add-dimension|add-mob|remove-mob|add-material|remove-material|add-food|remove-food|set-tab|run-client|answer|interpret-suite|set-art|set-carriers|paint-skin|edit-model|change|chat|ask|animate|hold|hold-tweak|reinstall-3d|make-3d|request-art|modify-model|import-model|set-body-plan|request-gametest|gametest|backup|restore|delete-backup)\b"
GIT_BLOCK = r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-z]*f|checkout\s+--\s+\.)"

def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 2
    tool = data.get("tool_name", "")
    inp = data.get("tool_input", {}) or {}
    agent = data.get("agent_type") or data.get("agent_name") or ""
    if tool in ("Bash", "PowerShell"):
        cmd = inp.get("command", "") or ""
        m = re.search(USER_ONLY, cmd)
        if m:
            print(f"Blocked: `{m.group(1)}` is USER-ONLY: the user does it in the tool. Say in plain words what you need from them.", file=sys.stderr)
            return 2
        if re.search(GIT_BLOCK, cmd):
            print("Blocked: git push/reset/clean are the user's actions. Commit locally and report.", file=sys.stderr)
            return 2
        print("Blocked: workers have no shell access. Request a reviewed operation in BlockMinion.", file=sys.stderr)
        return 2
    if tool in ("Write", "Edit", "MultiEdit") and agent == "researcher":
        path = (inp.get("file_path") or inp.get("path") or "").replace("\\", "/")
        if "/knowledge/" not in path and not path.startswith("knowledge/"):
            print("Blocked: the researcher writes only under knowledge/.", file=sys.stderr)
            return 2
    return 0

if __name__ == "__main__":
    sys.exit(main())
