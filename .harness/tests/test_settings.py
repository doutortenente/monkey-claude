"""Testes de .claude/settings.json: registro dos ganchos, sem regra que negue."""
import ast
import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / ".harness/tests/fixtures"
INPUTS = json.loads((FIXTURES / "hook_inputs.json").read_text(encoding="utf-8"))

# (event, matcher, script, onFailure): what each hook watches and what its failure does.
CONTRACT = [
    ("SessionStart", "startup|resume|clear|compact|fork", "session_start.py", "continue"),
    ("PostToolUse", "Edit|Write|NotebookEdit", "post_edit_check.py", "continue"),
    # Em Stop, a documentação diz que onFailure não tem efeito.
    ("Stop", None, "stop_verify.py", None),
]
RUNS_VERIFY = {"stop_verify.py"}


# Functions whose texts reach the owner through `systemMessage`; what the session reads stays out.
OWNER_TEXT = {
    "session_start.py": {"main"}, "post_edit_check.py": {"main"},
    "stop_verify.py": {"main", "handle", "failed_steps", "error_lines", "warn"},
}
FOR_THE_SESSION = {"reason"}
ORDERS_THE_OWNER = re.compile(r"`|\b(rode|leia|veja|bash|python3)\b", re.I)


def owner_texts(path):
    """String constants of the functions above and of the module's constants, without docstrings and reasons."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    roots = [functions[name] for name in OWNER_TEXT[path.name]]
    if roots:
        roots += [node for node in tree.body if isinstance(node, ast.Assign)]
    skipped, found = set(), []
    for node in [inner for root in roots for inner in ast.walk(root)]:
        if isinstance(node, ast.Dict):
            skipped |= {id(inner) for key, value in zip(node.keys, node.values)
                        if isinstance(key, ast.Constant) and key.value in FOR_THE_SESSION for inner in ast.walk(value)}
        elif isinstance(node, ast.FunctionDef) and ast.get_docstring(node):
            skipped.add(id(node.body[0].value))
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "compile":
            skipped |= {id(inner) for inner in ast.walk(node)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped:
            found.append(node)
    return [node.value for node in found if id(node) not in skipped]


def script_of(command):
    return re.search(r"\.claude/hooks/([\w.-]+\.py)", command)[1]


class SettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = json.loads((ROOT / ".claude/settings.json").read_text(encoding="utf-8"))
        cls.hooks = [(event, group.get("matcher"), hook) for event, groups in cls.settings["hooks"].items()
                     for group in groups for hook in group["hooks"]]

    def test_top_level_keys(self):
        self.assertEqual(set(self.settings), {"$schema", "hooks"})
        self.assertNotIn("permissions", self.settings)

    # hooks

    def test_hook_block_equals_contract(self):
        found = [(event, matcher, script_of(hook["command"]), hook.get("onFailure")) for event, matcher, hook in self.hooks]
        self.assertCountEqual(found, CONTRACT)
        self.assertEqual({hook["type"] for _, _, hook in self.hooks}, {"command"})

    def test_registered_commands_are_the_tested_ones(self):
        self.assertEqual({hook["command"] for _, _, hook in self.hooks}, set(INPUTS["commands"].values()))

    def test_timeouts_fit_the_verify_limit(self):
        nodes = json.loads((ROOT / ".harness/graph.json").read_text(encoding="utf-8"))["nodes"]
        limit = next(node for node in nodes if node["type"] == "loop")["spendCap"]["maxVerifySeconds"]
        for event, _, hook in self.hooks:
            with self.subTest(event=event, command=hook["command"][:80]):
                if script_of(hook["command"]) in RUNS_VERIFY:
                    self.assertEqual(hook["timeout"], limit + 30)
                else:
                    self.assertLessEqual(hook["timeout"], 60)

    def test_hooks_cannot_exit_2(self):
        """With the script missing, a hook still exits 0 with a notice."""
        with tempfile.TemporaryDirectory() as empty:
            env = {**os.environ, "CLAUDE_PROJECT_DIR": empty}
            for event, _, hook in self.hooks:
                with self.subTest(event=event):
                    done = subprocess.run(["sh", "-c", hook["command"]], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
                    self.assertTrue(hook["command"].endswith("exit 0; }"))
                    self.assertEqual((done.returncode, list(json.loads(done.stdout))), (0, ["systemMessage"]))

    def test_owner_text_gives_no_command_and_no_file_to_read(self):
        """The owner does not program: a message says what happened, or what to ask the session for."""
        texts = [(script_of(hook["command"]), re.search(r'"systemMessage":"([^"]*)"', hook["command"])[1])
                 for _, _, hook in self.hooks]
        self.assertEqual(len(texts), 3)
        for name in OWNER_TEXT:
            texts += [(name, text) for text in owner_texts(ROOT / ".claude/hooks" / name)]
        self.assertTrue(any("Falta você decidir" in text for _, text in texts))
        for name, text in texts:
            with self.subTest(script=name, text=text):
                self.assertIsNone(ORDERS_THE_OWNER.search(text))

    def test_owner_text_list_covers_every_message(self):
        for path in sorted((ROOT / ".claude/hooks").glob("*.py")):
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                speaks = isinstance(node, ast.FunctionDef) and any(
                    isinstance(inner, ast.Constant) and inner.value == "systemMessage"
                    or isinstance(inner, ast.Call) and getattr(inner.func, "id", "") == "warn" for inner in ast.walk(node))
                if speaks:
                    self.assertIn(node.name, OWNER_TEXT[path.name], path.name)

    def test_scripts_exist_and_are_executable(self):
        for _, _, hook in self.hooks:
            script = ROOT / ".claude/hooks" / script_of(hook["command"])
            with self.subTest(script=script.name):
                self.assertTrue(script.is_file())
                self.assertTrue(os.access(script, os.X_OK))

    # features

    def test_feature_checks_name_existing_test_files(self):
        features = json.loads((ROOT / ".harness/features.json").read_text(encoding="utf-8"))["features"]
        for feature in features:
            with self.subTest(feature=feature["id"]):
                words = shlex.split(feature["check"])
                self.assertTrue((ROOT / ".harness/tests" / words[words.index("-p") + 1]).is_file())


if __name__ == "__main__":
    unittest.main()
