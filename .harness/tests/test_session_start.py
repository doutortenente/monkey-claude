"""Testes de .claude/hooks/session_start.py num repositório temporário."""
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
COMMAND, SAMPLE = HOOKS["commands"]["SessionStart"], HOOKS["samples"]["SessionStart"]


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
    shutil.copytree(ROOT / ".claude/agents", repo / ".claude/agents")  # the graph names them
    for name in ("graph.json", "features.json", "progress.md"):
        shutil.copy(ROOT / ".harness" / name, repo / ".harness" / name)
    (repo / ".harness/failure-log.jsonl").write_text("", encoding="utf-8")
    shutil.copy(ROOT / ".gitignore", repo / ".gitignore")
    for command in (["init", "-q", "-b", "claude/x"], ["add", "-A"], ["commit", "-q", "-m", "inicial"]):
        subprocess.run(["git", *command], cwd=repo, env=clean_env(), check=True, capture_output=True)
    return repo


class SessionStartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name).resolve()
        cls.repo = make_repo(tmp.name)

    def run_raw(self, stdin, project=None, **extra):
        env = {**clean_env(), "CLAUDE_PROJECT_DIR": str(project or self.repo), **extra}
        return subprocess.run(["sh", "-c", COMMAND], input=stdin, env=env, cwd=self.tmp, capture_output=True, text=True)
    def lines(self, **extra):
        done = self.run_raw(json.dumps(SAMPLE), **extra)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        found = done.stdout.splitlines()
        self.assertLessEqual(len(found), 40)
        return found

    def broken(self, name, text):
        path = self.repo / name
        self.addCleanup(path.write_text, path.read_text(encoding="utf-8"), encoding="utf-8")
        path.write_text(text, encoding="utf-8")

    def test_shows_the_situation(self):
        lines = self.lines()
        self.assertEqual(lines[:2], ["[harness] início de sessão (startup)", "autoteste rápido: ok"])
        self.assertIn("== Agora ==", lines)
        self.assertIn("CLAUDE.md e .claude/rules/", lines[-1])
        self.assertTrue(lines[-1].endswith("Passagem de bastão: .harness/progress.md."), lines[-1])

    def test_failing_check_is_short_and_still_shows_the_situation(self):
        self.broken(".harness/features.json", "{quebrado" + " \n" * 60)
        self.broken(".harness/graph.json", "{}\n")
        lines = self.lines()
        self.assertIn("autoteste rápido: FALHOU", lines[1])
        self.assertIn("[verify] lint: FALHOU", lines[2])
        self.assertLessEqual(lines.index("== monkey-claude: situação =="), 7)
        self.assertIn("== Agora ==", lines)

    def test_inside_a_verification_says_it_did_not_run(self):
        self.assertIn("não rodou", self.lines(HARNESS_VERIFY_ACTIVE="1")[1])

    def test_valid_decision(self):
        # The text goes into the context as it is: it must not look like a JSON decision.
        self.assertTrue(self.lines()[0].startswith("[harness]"))

    def test_timeout(self):
        self.broken(".harness/bin/verify.sh", "sleep 30\n")
        self.broken(".harness/bin/status.py", "import time\ntime.sleep(30)\n")
        program = ("import sys; sys.path.insert(0, sys.argv[1]); import session_start as hook; "
                   "hook.QUICK_SECONDS = hook.STATUS_SECONDS = 0.3; hook.main()")
        done = subprocess.run([sys.executable, "-c", program, str(self.repo / ".claude/hooks")],
                              input=json.dumps(SAMPLE), env=clean_env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        lines = done.stdout.splitlines()
        self.assertIn("passou de 0.3 s", lines[1])
        self.assertIn("leia .harness/progress.md", lines[2])

    # failure modes

    def test_missing_script(self):
        done = self.run_raw(json.dumps(SAMPLE), project=self.tmp)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_crash(self):
        copy = self.tmp / "quebrado"
        (copy / ".claude/hooks").mkdir(parents=True)
        (copy / ".claude/hooks/session_start.py").write_text("raise SystemError\n", encoding="utf-8")
        done = self.run_raw(json.dumps(SAMPLE), project=copy)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_bad_stdin_gives_a_warning(self):
        for stdin in ("", "{", "[]"):
            with self.subTest(stdin=stdin):
                done = self.run_raw(stdin)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])


if __name__ == "__main__":
    unittest.main()
