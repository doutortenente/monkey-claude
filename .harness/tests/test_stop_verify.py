"""Testes de .claude/hooks/stop_verify.py com uma verificação de mentira."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = json.loads((ROOT / ".harness/tests/fixtures/hook_inputs.json").read_text(encoding="utf-8"))
COMMAND, SAMPLE = HOOKS["commands"]["Stop"], HOOKS["samples"]["Stop"]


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


class StopVerifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name).resolve()
        cls.repo = make_repo(tmp.name)

    def setUp(self):
        shutil.rmtree(self.repo / ".harness/.state", ignore_errors=True)
        subprocess.run(["git", "clean", "-fdq"], cwd=self.repo, env=clean_env(), check=True)
        subprocess.run(["git", "checkout", "-q", "."], cwd=self.repo, env=clean_env(), check=True)
        self.state = self.repo / ".harness/.state"
        self.ledger = self.repo / ".harness/failure-log.jsonl"
        self.runs = self.tmp / "vezes"
        self.runs.write_text("", encoding="utf-8")
        self.verify("echo tudo certo; exit 0")

    def verify(self, script):
        """The stand-in for verify.sh: counts its runs, then does `script`."""
        (self.tmp / "verify.sh").write_text(f"echo x >> {self.runs}\n{script}\n", encoding="utf-8")

    def count(self):
        return len(self.runs.read_text(encoding="utf-8").splitlines())

    def run_raw(self, stdin, project=None, **extra):
        env = {**clean_env(), "CLAUDE_PROJECT_DIR": str(project or self.repo), **extra}
        return subprocess.run(["sh", "-c", COMMAND], input=stdin, env=env, cwd=self.tmp, capture_output=True, text=True)

    def stop(self, active=False, env=None, **fields):
        """The JSON answer, or None; exactly one object at most."""
        data = {**SAMPLE, "stop_hook_active": active, **fields}
        done = self.run_raw(json.dumps(data), HARNESS_VERIFY_CMD=f"sh {self.tmp}/verify.sh", **(env or {}))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout) if done.stdout else None

    def halt(self):
        """Three stops with the same error; the answer to the last one."""
        self.verify("echo erro igual; exit 1")
        for active in (False, True):
            self.assertEqual(self.stop(active)["decision"], "block")
        return self.stop(True)

    def test_pass_is_silent_and_not_repeated(self):
        self.assertIsNone(self.stop())
        self.assertEqual(set(json.loads((self.state / "last-pass.json").read_text())), {"fingerprint", "at"})
        self.assertIsNone(self.stop())
        self.assertEqual(self.count(), 1)

    def test_any_change_verifies_again(self):
        self.stop()
        (self.repo / "novo.txt").write_text("a", encoding="utf-8")
        self.stop()
        self.assertEqual(self.count(), 2)
        with (self.repo / ".harness/progress.md").open("a", encoding="utf-8") as stream:
            stream.write("- linha\n")
        self.stop()
        self.assertEqual(self.count(), 3)
        for command in (["add", "-A"], ["commit", "-q", "-m", "x"]):
            subprocess.run(["git", *command], cwd=self.repo, env=clean_env(), check=True)
        self.addCleanup(subprocess.run, ["git", "reset", "-q", "--hard", "HEAD~1"], cwd=self.repo, env=clean_env())
        self.stop()
        self.assertEqual(self.count(), 4)

    def test_failure_blocks_with_the_output(self):
        self.verify("i=0; while [ $i -lt 80 ]; do i=$((i+1)); echo linha-$i; done; exit 1")
        answer = self.stop()
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "block")
        self.assertIn("tentativa 1 de 8", answer["reason"])
        self.assertIn("linha-80", answer["reason"])
        self.assertNotIn("linha-20\n", answer["reason"])
        self.assertFalse((self.state / "last-pass.json").exists())

    def test_long_output_is_cut(self):
        self.verify("head -c 9000 /dev/zero | tr '\\0' a; echo; exit 1")
        self.assertLess(len(self.stop()["reason"]), 4200)

    def test_third_identical_failure_halts(self):
        answer = self.halt()
        self.assertEqual(set(answer), {"systemMessage"})
        message = answer["systemMessage"]
        self.assertIn("o mesmo erro se repetiu várias vezes seguidas", message)
        self.assertIn("O erro:\nerro igual\n", message)
        self.assertNotIn("Etapa", message)  # this output names no step
        self.assertNotIn("salvo", message)  # a file without a commit is lost with the cloud machine
        self.assertIn("O que não foi enviado ao GitHub some quando esta sessão da nuvem fechar.", message)
        self.assertTrue(message.endswith("Falta você decidir: dar nova orientação ou parar aqui."), message)
        (line,) = self.ledger.read_text(encoding="utf-8").splitlines()
        entry = json.loads(line)
        self.assertEqual((entry["node"], entry["layer"], entry["session"]), ("verify_loop", "loop", "sessao-1"))
        self.assertEqual(entry["summary"], "a correção automática parou: o mesmo erro se repetiu várias vezes seguidas. Erro: erro igual")
        self.assertEqual(entry["action"], "aguardando o dono ou nova instrução")
        check = subprocess.run([sys.executable, str(self.repo / ".harness/bin/failure_log.py"), "validate"],
                               env=clean_env(), capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout)

    def test_halt_names_the_step_and_the_real_error(self):
        """Output shaped like verify.sh: what passed, headings, dots and the call trace stay out."""
        output = self.tmp / "saida.txt"
        output.write_text("""[verify] lint: ok
[verify] formatos: ok
[verify] testes: FALHOU
== test_soma.py
.F.
======================================================================
FAIL: test_soma (test_soma.SomaTest.test_soma)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/x/test_soma.py", line 9, in test_soma
    self.assertEqual(soma(2, 2), 4)
AssertionError: 5 != 4

----------------------------------------------------------------------
Ran 3 tests in 0.001s

FAILED (failures=1)
arquivos com falha: test_soma.py
[verify] RESULTADO: FALHOU (testes)
""", encoding="utf-8")
        self.verify(f"cat {output}; exit 1")
        for active in (False, True):
            self.stop(active)
        message = self.stop(True)["systemMessage"]
        self.assertIn("Etapa que falhou: testes, os ensaios automáticos. O erro:\nFAIL: test_soma (test_soma.SomaTest.test_soma)\n"
                      "AssertionError: 5 != 4\nA falha está anotada", message)
        self.assertNotIn(": ok", message)
        (line,) = self.ledger.read_text(encoding="utf-8").splitlines()
        self.assertTrue(json.loads(line)["summary"].endswith("Erro: FAIL: test_soma (test_soma.SomaTest.test_soma)"))

    def test_halt_without_any_output_still_says_something(self):
        self.verify("echo '[verify] lint: ok'; exit 1")
        for active in (False, True):
            self.stop(active)
        self.assertIn("a verificação não disse o motivo", self.stop(True)["systemMessage"])

    def test_every_limit_has_plain_words(self):
        hook = (self.repo / ".claude/hooks/stop_verify.py").read_text(encoding="utf-8")
        causes = set(re.findall(r'return "(\w+)"', (self.repo / ".harness/bin/loop_guard.py").read_text(encoding="utf-8")))
        self.assertIn("same_error", causes)
        for cause in causes:
            self.assertIn(f'"{cause}": "', hook)

    def test_unchanged_tree_does_not_loop_after_a_halt(self):
        self.halt()
        for active in (False, True):
            with self.subTest(active=active):
                self.assertIn("nada mudou desde a última parada", self.stop(active)["systemMessage"])
        self.assertEqual(self.count(), 3)
        self.assertEqual(len(self.ledger.read_text(encoding="utf-8").splitlines()), 1)

    def test_change_after_a_halt_starts_new_attempts(self):
        self.halt()
        (self.repo / "novo.txt").write_text("a", encoding="utf-8")
        self.assertIn("tentativa 1 de 8", self.stop()["reason"])

    def test_background_tasks(self):
        task = {"id": "t", "type": "subagent", "status": "running", "description": "d", "agent_type": "builder"}
        self.assertIsNone(self.stop(background_tasks=[task]))
        self.assertEqual(self.count(), 0)
        self.stop(background_tasks=[{**task, "type": "shell"}, {**task, "status": "completed"}])
        self.assertEqual(self.count(), 1)

    def test_active_verification_skips(self):
        self.assertIsNone(self.stop(env={"HARNESS_VERIFY_ACTIVE": "1"}))
        self.assertEqual(self.count(), 0)

    def test_corrupt_marks_are_kept_aside_and_replaced(self):
        self.state.mkdir(parents=True)
        for name in ("last-pass.json", "last-halt.json"):
            (self.state / name).write_text("{quebrado", encoding="utf-8")
        self.assertIsNone(self.stop())
        self.assertEqual(self.count(), 1)
        self.assertIn("fingerprint", json.loads((self.state / "last-pass.json").read_text()))
        self.assertEqual(len(list(self.state.glob("last-pass.json.corrupt-*"))), 1)
        (self.repo / "novo.txt").write_text("a", encoding="utf-8")
        self.halt()
        self.assertIn("fingerprint", json.loads((self.state / "last-halt.json").read_text()))
        self.assertEqual(len(list(self.state.glob("last-halt.json.corrupt-*"))), 1)

    def test_failure_without_a_working_counter_does_not_hold_the_session(self):
        self.verify("echo erro do teste; exit 1")
        (self.repo / ".harness/graph.json").write_text("{", encoding="utf-8")
        answer = self.stop()
        self.assertEqual(set(answer), {"systemMessage"})
        self.assertIn("erro do teste", answer["systemMessage"])

    def test_valid_decision(self):
        self.verify("exit 1")
        self.assertEqual(self.stop()["decision"], "block")

    def test_timeout(self):
        graph = json.loads((self.repo / ".harness/graph.json").read_text(encoding="utf-8"))
        next(n for n in graph["nodes"] if n["type"] == "loop")["spendCap"]["maxVerifySeconds"] = 1
        (self.repo / ".harness/graph.json").write_text(json.dumps(graph), encoding="utf-8")
        self.verify("sleep 30")
        answer = self.stop()
        self.assertEqual(answer["decision"], "block")
        self.assertIn("a verificação passou de 1 s", answer["reason"])

    # failure modes

    def test_missing_script(self):
        done = self.run_raw(json.dumps(SAMPLE), project=self.tmp)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_crash(self):
        copy = self.tmp / "quebrado"
        (copy / ".claude/hooks").mkdir(parents=True)
        (copy / ".claude/hooks/stop_verify.py").write_text("raise SystemError\n", encoding="utf-8")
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
