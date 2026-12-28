"""Testes de .harness/bin/status.py num repositório temporário."""
import json
import os
import shutil
import subprocess
import sys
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
}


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
    """Só os scripts que o status.py usa, com registros próprios."""
    repo = Path(tmp) / "repo"
    (repo / ".harness/bin").mkdir(parents=True)
    for name in ("status.py", "graph.py", "failure_log.py"):
        shutil.copy(ROOT / ".harness/bin" / name, repo / ".harness/bin" / name)
    for name, content in RECORDS.items():
        (repo / name).write_text(content, encoding="utf-8")
    for command in (["init", "-q", "-b", "claude/x"], ["add", "-A"], ["commit", "-q", "-m", "inicial"]):
        subprocess.run(["git", *command], cwd=repo, env=clean_env(), check=True, capture_output=True)
    return repo


class StatusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = make_repo(tmp.name)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        shutil.copytree(self.template, self.repo)
        self.features = self.repo / ".harness/features.json"

    def status(self, *args, **extra_env):
        result = subprocess.run(
            [sys.executable, str(self.repo / ".harness/bin/status.py"), *args],
            cwd=self.repo, env={**clean_env(), **extra_env}, capture_output=True, text=True,
        )
        return result.returncode, result.stdout.splitlines()

    def write_checks(self, *checks):
        features = [
            {"id": f"F{n:03}", "title": "ação", "acceptance": ["a"], "check": check, "passes": check == "false"}
            for n, check in enumerate(checks, 1)
        ]
        self.features.write_text(json.dumps({"version": 1, "features": features}), encoding="utf-8")

    def passes(self):
        return [f["passes"] for f in json.loads(self.features.read_text(encoding="utf-8"))["features"]]

    def test_summary_content(self):
        self.write_checks("true", "false")
        code, lines = self.status()
        self.assertEqual(code, 0)
        self.assertEqual(lines[:3], [
            "== monkey-claude: situação ==", "ramo: claude/x, 1 arquivo(s) sem commit", "grafo: VALID, 5 ondas",
        ])
        for expected in ("== Agora ==", "== Próximo ==", "recursos do harness conferidos: 1 de 2 passam; faltam F001"):
            self.assertIn(expected, lines)
        self.assertEqual(lines[-2:], ["recursos do harness conferidos: 1 de 2 passam; faltam F001",
                                      "sem falhas registradas"])

    def test_each_failure_says_what_was_done(self):
        entries = [{"ts": "2026-01-01T00:00:00Z", "layer": "loop", "node": "none", "summary": f"falha {n}",
                    "action": f"conserto {n}"} for n in range(4)]
        ledger = "".join(json.dumps(entry) + "\n" for entry in entries)
        (self.repo / ".harness/failure-log.jsonl").write_text(ledger, encoding="utf-8")
        code, lines = self.status()
        self.assertEqual(code, 0)
        self.assertEqual(lines[-7:], ["== Últimas falhas (cada uma traz o que foi feito) =="] + [
            line for n in (1, 2, 3)
            for line in (f"2026-01-01T00:00:00Z [loop] none: falha {n}", f"  feito: conserto {n}")
        ])

    def test_unreadable_state_gets_one_plain_line(self):
        state = self.repo / ".harness/.state"
        state.mkdir()
        (state / "last-pass.json").write_text("{}", encoding="utf-8")
        before = self.status()[1]
        self.assertFalse([line for line in before if line.startswith("estado")], before)
        (state / "verdicts.json").write_text("lixo{", encoding="utf-8")
        code, lines = self.status()
        self.assertEqual(code, 0)
        self.assertEqual([line for line in lines if line.startswith("estado")],
                         ["estado: verdicts.json ilegível e ignorado; ele é refeito sozinho"])
        self.assertNotIn("lixo", "\n".join(lines))
        for n in range(40):
            (state / f"loop-{n}.json").write_text("[]", encoding="utf-8")
        code, lines = self.status()
        self.assertEqual(code, 0)
        found = [line for line in lines if line.startswith("estado")]
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("estado: 41 arquivos ilegíveis e ignorados;"), found)
        self.assertLessEqual(len(found[0]), 200)

    def test_at_most_30_lines_of_200_chars(self):
        body = "".join(f"## {title}\n" + ("- " + "x" * 400 + "\n") * 40 for title in
                       ("Agora", "Próximo", "Histórico"))
        (self.repo / ".harness/progress.md").write_text("# Passagem de bastão\n" + body, encoding="utf-8")
        entry = {"ts": "2026-01-01T00:00:00Z", "layer": "loop", "node": "none", "summary": "y" * 500,
                 "action": "z" * 500}
        (self.repo / ".harness/failure-log.jsonl").write_text((json.dumps(entry) + "\n") * 9, encoding="utf-8")
        self.write_checks(*["true"] * 90)
        code, lines = self.status()
        self.assertEqual(code, 0)
        self.assertLessEqual(len(lines), 30)
        self.assertEqual(max(map(len, lines)), 200)
        self.assertEqual(len([line for line in lines if line.startswith("- x")]), 12)
        self.assertEqual(len([line for line in lines if "yyy" in line]), 3)
        self.assertEqual(len([line for line in lines if line.startswith("  feito: zzz")]), 3)

    def test_broken_parts_still_exit_0(self):
        self.features.write_text("{", encoding="utf-8")
        (self.repo / ".harness/progress.md").unlink()
        (self.repo / ".harness/graph.json").write_text("[]", encoding="utf-8")
        (self.repo / ".harness/bin/failure_log.py").write_text("x = (\n", encoding="utf-8")
        shutil.rmtree(self.repo / ".git")
        code, lines = self.status()
        self.assertEqual(code, 0)
        for part in ("ramo", "Agora", "Próximo", "recursos", "últimas falhas"):
            self.assertTrue([line for line in lines if line.startswith(f"{part}: não consegui ler (")], lines)
        self.assertIn("grafo: INVALID, 1 erro(s)", lines)

    def test_check_features_write_stores_results(self):
        self.write_checks("true", "false", "comando-que-nao-existe", "'aspas abertas")
        self.assertEqual(self.status("--check-features"),
                         (1, ["F001: passa", "F002: falha", "F003: falha", "F004: falha"]))
        self.assertEqual(self.passes(), [False, True, False, False])
        self.assertEqual(self.status("--check-features", "--write")[0], 1)
        self.assertEqual(self.passes(), [True, False, False, False])
        self.assertIn("ação", self.features.read_text(encoding="utf-8"))
        self.write_checks("true")
        self.assertEqual(self.status("--check-features", "--write"), (0, ["F001: passa"]))

    def test_check_does_not_inherit_active_verify(self):
        self.write_checks("sh -c 'test -z \"$HARNESS_VERIFY_ACTIVE\"'")
        self.assertEqual(self.status("--check-features", HARNESS_VERIFY_ACTIVE="1")[0], 0)

    def test_check_with_zero_tests_fails(self):
        self.write_checks("sh -c 'echo; echo Ran 0 tests in 0.000s'")
        self.assertEqual(self.status("--check-features"), (1, ["F001: falha"]))

    def test_write_alone_is_usage_error(self):
        self.assertEqual(self.status("--write")[0], 2)


if __name__ == "__main__":
    unittest.main()
