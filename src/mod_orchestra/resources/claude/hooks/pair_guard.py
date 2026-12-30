"""Extra PreToolUse check for a direct worker with a private project copy."""
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sys


def inside_stage():
    try:
        data = json.load(sys.stdin)
        tool, inp = data["tool_name"], data["tool_input"]
        root = Path(os.environ["CLAUDE_PROJECT_DIR"])
        if not root.is_absolute():
            return False
        raw = inp.get("path", ".") if tool in ("Glob", "Grep") else inp["file_path"]
        rel = (root / raw).relative_to(root)
        if tool == "Glob":
            pattern = PureWindowsPath(inp["pattern"])
            if pattern.anchor or ".." in pattern.parts or ":" in str(pattern):
                return False
        if ".." in rel.parts or ":" in str(rel):
            return False
        path = root
        for part in ("", *rel.parts):
            if part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved():
                return False
            path /= part
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))):
                return False
        return True
    except (KeyError, OSError, ValueError, TypeError, AttributeError):
        return False


if __name__ == "__main__" and not inside_stage():
    print("Blocked: stay inside this worker's private workspace.", file=sys.stderr)
    sys.exit(2)
