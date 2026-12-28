"""Testes de .claude/hooks/post_edit_check.py num repositório temporário."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = json.loads((ROOT / ".harness/tests/fixtures/hook_inputs.json").read_text(encoding="utf-8"))
COMMAND, SAMPLE = HOOKS["commands"]["PostToolUse_Write"], HOOKS["samples"]["PostToolUse_Write"]


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"}
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"], env[f"GIT_{role}_EMAIL"] = "Teste", "teste@example.invalid"
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def make_repo(tmp):
    repo = Path(tmp).resolve() / "repo"
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(ROOT / ".harness/bin", repo / ".harness/bin", ignore=ignore)
    shutil.copytree(ROOT / ".claude/hooks", repo / ".claude/hooks", ignore=ignore)
    for name in ("graph.json", "features.json", "progress.md"):
        shutil.copy(ROOT / ".harness" / name, repo / ".harness" / name)
    (repo / ".harness/failure-log.jsonl").write_text("", encoding="utf-8")
    shutil.copy(ROOT / ".gitignore", repo / ".gitignore")
    for command in (["init", "-q", "-b", "claude/x"], ["add", "-A"], ["commit", "-q", "-m", "inicial"]):
        subprocess.run(["git", *command], cwd=repo, env=clean_env(), check=True, capture_output=True)
    return repo


class PostEditCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name).resolve()
        cls.repo = make_repo(tmp.name)

    def run_raw(self, stdin, project=None, **extra):
        env = {**clean_env(), "CLAUDE_PROJECT_DIR": str(project or self.repo), **extra}
        return subprocess.run(["sh", "-c", COMMAND], input=stdin, env=env, cwd=self.tmp, capture_output=True, text=True)
    def check(self, path, text, key="file_path"):
        """Output of the hook after `text` is written to `path`, or None when it is silent."""
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        self.addCleanup(target.unlink)
        done = self.run_raw(json.dumps({**SAMPLE, "cwd": str(self.repo), "tool_input": {key: str(target)}}))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout) if done.stdout else None

    def test_broken_json_is_reported(self):
        original = (self.repo / ".harness/graph.json").read_text(encoding="utf-8")
        self.addCleanup((self.repo / ".harness/graph.json").write_text, original, encoding="utf-8")
        answer = self.check(".harness/graph.json", "{\n")
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "block")
        self.assertIn(".harness/graph.json foi salvo", answer["reason"])

    def test_broken_python_gives_the_line(self):
        answer = self.check("src/a.py", "x = 1\ny = (\n")
        self.assertEqual(answer["decision"], "block")
        self.assertRegex(answer["reason"], r"src/a\.py:2: erro de sintaxe")

    def test_good_file_is_silent(self):
        self.assertIsNone(self.check("src/a.py", "x = 1\n"))
        self.assertIsNone(self.check("src/a.ipynb", "{}\n", key="notebook_path"))

    def test_file_outside_or_ignored_or_missing_is_silent(self):
        for path in ("../fora.py", ".harness/.state/x.py", "secrets/x.py"):
            with self.subTest(path=path):
                self.assertIsNone(self.check(path, "x = (\n"))
        gone = {**SAMPLE, "tool_input": {"file_path": str(self.repo / "sumiu.py")}}
        self.assertEqual(self.run_raw(json.dumps(gone)).stdout, "")

    def test_valid_decision(self):
        self.assertEqual(self.check("a b.py", "x = 1 \n")["decision"], "block")

    def test_timeout(self):
        lint = self.repo / ".harness/bin/lint.py"
        original = lint.read_text(encoding="utf-8")
        self.addCleanup(lint.write_text, original, encoding="utf-8")
        lint.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        program = ("import sys; sys.path.insert(0, sys.argv[1]); import post_edit_check as hook; "
                   "hook.CHECK_SECONDS = 0.3; hook.main()")
        data = {**SAMPLE, "tool_input": {"file_path": str(self.repo / ".gitignore")}}
        done = subprocess.run([sys.executable, "-c", program, str(self.repo / ".claude/hooks")], input=json.dumps(data),
                              env=clean_env(), capture_output=True, text=True)
        self.assertIn("lint.py passou de 0.3 s", json.loads(done.stdout)["systemMessage"])

    # failure modes

    def test_missing_script(self):
        done = self.run_raw(json.dumps(SAMPLE), project=self.tmp)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_crash(self):
        copy = self.tmp / "quebrado"
        (copy / ".claude/hooks").mkdir(parents=True)
        (copy / ".claude/hooks/post_edit_check.py").write_text("raise SystemError\n", encoding="utf-8")
        done = self.run_raw(json.dumps(SAMPLE), project=copy)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_bad_stdin_gives_a_warning(self):
        for stdin in ("", "{", "[]", "{}", '{"tool_input": {}}'):
            with self.subTest(stdin=stdin):
                done = self.run_raw(stdin)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])


if __name__ == "__main__":
    unittest.main()
