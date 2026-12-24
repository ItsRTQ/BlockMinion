"""Everything only the user may do must be doable from the UI: the tool is meant to be usable with no terminal at all.

Each USER-ONLY command of the CLI has a route the UI calls, under the same name or the one in SAME_AS, or it is listed
in CLI_ONLY with the reason. A new command with neither fails here, so the gap is decided, not discovered by a user."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src/mod_orchestra"

SAME_AS = {   # CLI command -> the route of the UI that does the same thing
    "approve-spec": "approve", "set-carriers": "behavior-carriers", "edit-model": "model-edit", "import-model": "model-import", "hold-tweak": "hold",
    "make-3d": "item3d", "request-art": "art-pass", "modify-model": "chat",
    "remove-mob": "remove-feature", "remove-material": "remove-feature", "remove-food": "remove-feature", "remove-ore": "remove-feature",
}
CLI_ONLY = {   # known gaps: what the UI does not offer yet (or never should), and why
    "add-task": "an ad-hoc task on the board; the chat and the buttons create every task a user needs",
    "add-recipe": "GAP: recipes are added to the spec from the CLI only",
    "remove-recipe": "GAP: recipes are removed from the spec from the CLI only",
    "add-drop": "GAP: what a block drops is set from the CLI only",
    "set-tab": "GAP: the creative tab is set from the CLI only",
    "set-body-plan": "GAP: a mob's body plan is chosen when the mob is added; changing it later is CLI only",
    "paint-skin": "a developer's shortcut to the designer's own tool",
    "accept-changes": "GAP: accepting files changed outside a task is CLI only",
    "release": "a developer's task lease recovery command, unrelated to downloading a package",
    "add-sound": "GAP: the server has the route (`set-sound`) and no page calls it",
    "set-variants": "GAP: the server has the route and no page calls it (variants are chosen when the block is added)",
    "interpret-suite": "a developer's check of the interpreter, not a user action",
    "break": "a developer's tool that breaks a build on purpose for tests",
}


def user_only_commands() -> list[str]:
    src = (ROOT / "cli.py").read_text(encoding="utf8")
    return [name for name, text in re.findall(r'add_parser\(\s*"([a-z0-9-]+)"\s*,\s*help="([^"]*)"', src) if "USER-ONLY" in text]


class UiParity(unittest.TestCase):
    def test_every_user_only_command_has_its_place_in_the_ui_or_a_stated_reason(self):
        server = (ROOT / "ui.py").read_text(encoding="utf8")
        pages = "".join(p.read_text(encoding="utf8") for p in sorted((ROOT / "static").glob("*.js")))
        commands = user_only_commands()
        self.assertGreater(len(commands), 40, "the CLI's help no longer marks its USER-ONLY commands the way this test reads them")
        missing = []
        for cmd in commands:
            if cmd in CLI_ONLY:
                continue
            route = SAME_AS.get(cmd, cmd)
            in_server = re.search(r'["/]' + re.escape(route) + r'["/)]', server) is not None
            in_pages = re.search(r'[/"`]' + re.escape(route) + r'(?![a-z0-9-])', pages) is not None
            if not (in_server and in_pages):
                missing.append(f"{cmd} (route {route!r}: server {'yes' if in_server else 'NO'}, pages {'yes' if in_pages else 'NO'})")
        self.assertEqual(missing, [], "USER-ONLY commands the UI cannot do: give each a route and a control, or list it in CLI_ONLY with the reason")
        self.assertEqual(sorted(set(CLI_ONLY) - set(commands)), [], "CLI_ONLY names commands that no longer exist")
        self.assertEqual(sorted(set(SAME_AS) - set(commands)), [], "SAME_AS names commands that no longer exist")
        self.assertFalse(set(CLI_ONLY) & set(SAME_AS))

    def test_answering_a_worker_is_in_the_ui(self):
        self.assertIn('parts[3] == "answer"', (ROOT / "ui.py").read_text(encoding="utf8"))
        self.assertIn("/answer`", (ROOT / "static/app.js").read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
