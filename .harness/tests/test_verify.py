"""Testes de .harness/bin/verify.sh num repositório temporário com um teste trivial."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GRAPH_TEXT = (ROOT / ".harness/graph.json").read_text(encoding="utf-8")
FEATURE = {"id": "F001", "title": "ação", "acceptance": ["a"], "check": "true", "passes": False}
# Registros próprios do teste: o conteúdo real do repositório muda a cada sessão.
RECORDS = {
    ".harness/graph.json": GRAPH_TEXT,
    ".harness/features.json": json.dumps({"version": 1, "features": [FEATURE]}) + "\n",
    ".harness/progress.md": "# Passagem de bastão\n## Agora\n- a\n## Próximo\n- b\n## Histórico\n",
    ".harness/failure-log.jsonl": "",
    **{f".claude/agents/{name}.md": f"---\nname: {name}\ndescription: x\n---\n"
       for name in ("builder", "test-writer", "supervisor")},
}
TRIVIAL_TEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertTrue({})\n"


def clean_env():
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"
    }
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Teste"
        env[f"GIT_{role}_EMAIL"] = "teste@example.invalid"
    return env


def make_repo(tmp):
    """Só os scripts que o verify.sh chama, com registros próprios e um teste trivial."""
    repo = Path(tmp) / "repo"
    (repo / ".harness/bin").mkdir(parents=True)
    (repo / ".harness/tests").mkdir()
    for name in ("verify.sh", "lint.py", "typecheck.py", "graph.py", "failure_log.py"):
        shutil.copy(ROOT / ".harness/bin" / name, repo / ".harness/bin" / name)
    (repo / ".claude/agents").mkdir(parents=True)
    for name, content in RECORDS.items():
        (repo / name).write_text(content, encoding="utf-8")
    (repo / ".harness/tests/test_trivial.py").write_text(TRIVIAL_TEST.format("True"), encoding="utf-8")
    for command in (["init", "-q", "-b", "claude/x"], ["add", "-A"], ["commit", "-q", "-m", "inicial"]):
        subprocess.run(["git", *command], cwd=repo, env=clean_env(), check=True, capture_output=True)
    return repo


class VerifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = make_repo(tmp.name)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        shutil.copytree(self.template, self.repo)

    def verify(self, *args, **extra_env):
        result = subprocess.run(
            ["bash", str(self.repo / ".harness/bin/verify.sh"), *args],
            cwd=self.tmp, env={**clean_env(), **extra_env}, capture_output=True, text=True,
        )
        return result.returncode, result.stdout.splitlines()

    def break_graph_and_test(self):
        (self.repo / ".harness/graph.json").write_text("{}\n", encoding="utf-8")
        (self.repo / ".harness/tests/test_trivial.py").write_text(TRIVIAL_TEST.format("False"), encoding="utf-8")

    def test_ok_exit_zero(self):
        code, lines = self.verify()
        self.assertEqual(lines, [
            "[verify] lint: ok", "[verify] formatos: ok", "[verify] grafo: ok", "[verify] testes: ok",
            "[verify] total: 1 testes", "[verify] RESULTADO: OK",
        ])
        self.assertEqual(code, 0)

    def test_failure_runs_all_steps_and_names_them(self):
        self.break_graph_and_test()
        code, lines = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("[verify] lint: ok", lines)
        for step in ("formatos", "grafo", "testes"):
            self.assertIn(f"[verify] {step}: FALHOU", lines)
        self.assertIn("INVALID", lines)
        self.assertEqual(lines[-1], "[verify] RESULTADO: FALHOU (formatos, grafo, testes)")

    def test_failure_output_is_cut_at_60_lines(self):
        source = "\n".join(f"a{n} = {n} " for n in range(100)) + "\n"
        (self.repo / "longo.py").write_text(source, encoding="utf-8")
        code, lines = self.verify("--quick")
        self.assertEqual(code, 1)
        start = lines.index("[verify] lint: FALHOU")
        self.assertEqual(lines.index("[verify] formatos: ok") - start - 1, 60)

    def test_report_exits_zero_and_prints_code(self):
        self.break_graph_and_test()
        code, lines = self.verify("--report")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-2:], [
            "[verify] RESULTADO: FALHOU (formatos, grafo, testes)", "[verify] código de saída: 1",
        ])

    def only_test_step(self):
        """Troca os outros passos por scripts vazios, para o teste ser rápido."""
        for name in ("lint.py", "typecheck.py", "graph.py"):
            (self.repo / ".harness/bin" / name).write_text("", encoding="utf-8")

    def write_test(self, name, content):
        (self.repo / ".harness/tests" / name).write_text(content, encoding="utf-8")

    def steps(self, lines):
        """Sem as durações, que mudam a cada vez."""
        return [re.sub(r" in [\d.]+s$", "", line) for line in lines]

    def test_each_test_file_runs_and_counts(self):
        self.only_test_step()
        for name in ("test_a.py", "test_b.py", "testc.py"):
            self.write_test(name, TRIVIAL_TEST.format("True"))
        code, lines = self.verify()
        self.assertEqual((code, lines[-2:]), (0, ["[verify] total: 4 testes", "[verify] RESULTADO: OK"]))

    def test_failures_in_name_order_whatever_the_jobs(self):
        self.only_test_step()
        slow = "import time\ntime.sleep(0.3)\n"  # o primeiro em nome é o último a terminar
        self.write_test("test_a.py", slow + TRIVIAL_TEST.format("False"))
        self.write_test("test_b.py", TRIVIAL_TEST.format("True"))
        self.write_test("test_c.py", TRIVIAL_TEST.format("False"))
        code, lines = self.verify()
        self.assertEqual(code, 1)
        self.assertEqual([line for line in lines if line.startswith("== ")], ["== test_a.py", "== test_c.py"])
        self.assertEqual(sum("AssertionError: False is not true" in line for line in lines), 2)
        self.assertEqual(lines[-3:], [
            "arquivos com falha: test_a.py, test_c.py", "Ran 4 tests no total", "[verify] RESULTADO: FALHOU (testes)",
        ])
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                again, output = self.verify(HARNESS_TEST_JOBS=jobs)
                self.assertEqual((again, self.steps(output)), (code, self.steps(lines)))

    def test_file_without_tests_fails(self):
        self.only_test_step()
        # O segundo encerra o processo com sucesso antes de qualquer teste.
        for content in ("", "import os\nos._exit(0)\n"):
            with self.subTest(content=content):
                self.write_test("test_vazio.py", content)
                code, lines = self.verify()
                self.assertEqual(code, 1)
                self.assertIn("nenhum teste rodou neste arquivo", lines)
                self.assertIn("arquivos com falha: test_vazio.py", lines)

    def test_file_in_a_subfolder_fails(self):
        self.only_test_step()
        for folder in ("fixtures", "unidade", "__pycache__"):
            (self.repo / ".harness/tests" / folder).mkdir()
        self.write_test("fixtures/dados.py", "x = 1\n")
        self.write_test("__pycache__/test_trivial.cpython-313.pyc", "")
        self.assertEqual(self.verify()[0], 0)
        self.write_test("unidade/test_perdido.py", TRIVIAL_TEST.format("True"))
        code, lines = self.verify()
        self.assertEqual((code, lines[-4:]), (1, [
            "[verify] testes: FALHOU",
            ".harness/tests/unidade/test_perdido.py: este teste não roda nesta pasta; "
            "mova o arquivo para `.harness/tests/`",
            "Ran 1 tests no total", "[verify] RESULTADO: FALHOU (testes)",
        ]))

    def test_no_test_file_fails(self):
        self.only_test_step()
        (self.repo / ".harness/tests/test_trivial.py").unlink()
        code, lines = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("nenhum arquivo de teste em .harness/tests", lines)
        self.assertEqual(lines[-1], "[verify] RESULTADO: FALHOU (testes)")

    def test_bad_jobs_exit_2(self):
        for jobs in ("0", "-1", "dois"):
            with self.subTest(jobs=jobs):
                self.assertEqual(self.verify(HARNESS_TEST_JOBS=jobs), (2, []))

    def test_temporary_files_are_removed(self):
        self.only_test_step()
        folder = self.tmp / "temporarios"
        folder.mkdir()
        self.assertEqual(self.verify(TMPDIR=str(folder))[0], 0)
        self.write_test("test_a.py", TRIVIAL_TEST.format("False"))
        self.assertEqual(self.verify(TMPDIR=str(folder))[0], 1)
        # Interrompido no meio: o próprio teste manda o sinal ao verify.sh.
        self.write_test("test_a.py", "import os, signal\nos.kill(int(os.environ['VERIFY_PID']), signal.SIGTERM)\n")
        script = 'export VERIFY_PID=$$; exec bash "$0"'
        done = subprocess.run(["bash", "-c", script, str(self.repo / ".harness/bin/verify.sh")],
                              env={**clean_env(), "TMPDIR": str(folder)}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 143)
        self.assertEqual(list(folder.iterdir()), [])

    def test_quick_skips_tests(self):
        (self.repo / ".harness/tests/test_trivial.py").write_text(TRIVIAL_TEST.format("False"), encoding="utf-8")
        for options in (["--quick", "--report"], ["--report", "--quick"]):
            with self.subTest(options=options):
                code, lines = self.verify(*options)
                self.assertEqual(code, 0)
                self.assertFalse([line for line in lines if "testes" in line])
                self.assertEqual(lines[-2:], ["[verify] RESULTADO: OK", "[verify] código de saída: 0"])

    def test_nested_refused_exit_3(self):
        code, lines = self.verify(HARNESS_VERIFY_ACTIVE="1")
        self.assertEqual((code, lines), (3, ["[verify] verificação dentro de verificação recusada"]))

    def test_unknown_option_exit_2(self):
        code, lines = self.verify("--rapido")
        self.assertEqual((code, lines), (2, []))


if __name__ == "__main__":
    unittest.main()
