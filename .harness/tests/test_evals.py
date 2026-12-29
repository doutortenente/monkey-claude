"""Testes de .harness/bin/evals.py num repositório temporário, com um `claude` falso."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / ".harness/bin"))

import evals

REAL_CASES = ROOT / ".harness/evals/cases.json"
SIGNATURE = "abc123"
ENTRY = {"ts": "2026-01-01T00:00:00Z", "session": "s", "node": "none", "layer": "harness",
         "signature": SIGNATURE, "summary": "falhou", "action": "corrigido"}
# Anota como foi chamado e o que viu na cópia; depois faz e responde o que o teste mandou.
FAKE_CLAUDE = """#!{python}
import json, os, subprocess, sys
call = {{
    "args": sys.argv[1:], "cwd": os.getcwd(), "verify": os.environ.get("HARNESS_VERIFY_CMD"),
    "files": sorted(os.path.relpath(os.path.join(d, f)) for d, _, fs in os.walk(".") for f in fs if ".git/" not in d + "/"),
    "remotes": subprocess.run(["git", "remote"], capture_output=True, text=True).stdout,
    "commits": subprocess.run(["git", "rev-list", "--count", "HEAD"], capture_output=True, text=True).stdout.strip(),
}}
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(call) + "\\n")
number = len(open(os.environ["FAKE_LOG"]).readlines())
if os.environ.get("FAKE_WRITE"):
    open(os.environ["FAKE_WRITE"], "w").write("feito\\n")
if os.environ.get("FAKE_RAW"):
    print(os.environ["FAKE_RAW"])
    sys.exit(1)
answers = json.loads(os.environ["FAKE_ANSWERS"])
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.01,
                  "result": answers[(number - 1) % len(answers)]}}))
"""


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HARNESS_", "GIT_", "FAKE_")) and k != "CLAUDE_PROJECT_DIR"}
    # As configurações de git da máquina (assinatura, ganchos) ficam fora dos testes.
    return {**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def case(**changes):
    return {"id": "caso-1", "signature": SIGNATURE, "prompt": "faça", "checks": {"must_match": ["certo"]}, **changes}


class EvalsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "repo"
        (self.root / ".harness/evals").mkdir(parents=True)
        (self.root / "peca").mkdir()
        (self.root / "peca/regra.md").write_text("regra\n", encoding="utf-8")
        (self.root / "fica.md").write_text("fica\n", encoding="utf-8")
        (self.root / ".harness/failure-log.jsonl").write_text(json.dumps(ENTRY) + "\n", encoding="utf-8")
        self.write(case())
        fake = self.base / "bin/claude"
        fake.parent.mkdir()
        fake.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        fake.chmod(0o755)
        self.log = self.base / "calls.jsonl"
        self.git("init", "-q")
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=self.root, env=clean_env(), check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def write(self, *cases):
        text = json.dumps({"version": 1, "cases": list(cases)})
        (self.root / ".harness/evals/cases.json").write_text(text, encoding="utf-8")

    def main(self, *args, **extra):
        """(código de saída, linhas do stdout, stderr)"""
        env = {**clean_env(), "FAKE_LOG": str(self.log), "FAKE_ANSWERS": '["certo"]', **extra}
        env.setdefault("PATH", "")
        env["PATH"] = f"{self.base / 'bin'}{os.pathsep}{env['PATH']}"
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
        with mock.patch.object(sys, "argv", ["evals.py", *map(str, args)]), \
                mock.patch.object(evals.graph, "repo_root", lambda: self.root), \
                mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = evals.main()
            except SystemExit as stop:
                code = stop.code
        out.flush()
        return code, out.buffer.getvalue().decode("utf-8").splitlines(), err.getvalue()

    def run_evals(self, *args, budget="1", **extra):
        return self.main("run", "--max-budget-usd", budget, *args, **extra)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_list_and_validate(self):
        self.assertEqual(self.main("list")[:2], (0, [f"caso-1 [{SIGNATURE}]: faça"]))
        self.assertEqual(self.main("validate")[:2], (0, ["avaliações: ok (1 casos)"]))
        self.assertEqual(self.calls(), [])

    def test_validate_refuses_a_bad_case(self):
        bad = {
            "assinatura não existe": case(signature="inventada"),
            "as chaves precisam ser": {"id": "caso-1"},
            "id só aceita": case(id="com espaço"),
            "prompt precisa": case(prompt=" "),
            "prompt não pode": case(prompt="--model x"),
            "expressão inválida": case(checks={"must_match": ["("]}),
            "checks precisa": case(checks={}),
            "commands precisa": case(checks={"commands": []}),
            "dentro da cópia: ../fora": case(setup={"../fora": ""}),
            "dentro da cópia: /tmp/fora": case(setup={"/tmp/fora": ""}),
            "dentro da cópia: .git/config": case(setup={".git/config": ""}),
        }
        for expected, item in bad.items():
            with self.subTest(expected):
                self.write(item)
                code, lines, _ = self.main("validate")
                self.assertEqual((code, len(lines)), (1, 1), lines)
                self.assertIn(expected, lines[0])
                self.assertEqual(self.run_evals()[0], 2)
        self.write(case(), case())
        self.assertEqual(self.main("validate")[:2], (1, ["caso-1: id repetido"]))
        self.assertEqual(self.calls(), [])

    def test_run_needs_a_budget(self):
        self.assertEqual(self.main("run")[0], 2)
        for value in ("0", "-1", "nan", "inf", "muito", "0.00001"):
            with self.subTest(value):
                self.assertEqual(self.run_evals(budget=value)[0], 2)
        self.assertEqual(self.calls(), [])

    def test_run_splits_the_budget_and_counts_trials(self):
        self.write(case(), case(id="caso-2"))
        code, lines, _ = self.run_evals("--trials", 2, "--model", "haiku", FAKE_ANSWERS='["certo", "errado"]')
        self.assertEqual((code, len(lines)), (1, 2))
        self.assertTrue(lines[0].startswith("caso-1: 1/2 (faltou na resposta: certo"), lines)
        calls = self.calls()
        self.assertEqual(len({call["cwd"] for call in calls}), 4)
        for call in calls:
            args = call["args"]
            self.assertEqual(args[:2], ["-p", "faça"])
            self.assertEqual(args[args.index("--max-budget-usd") + 1], "0.2500")
            self.assertEqual(args[args.index("--model") + 1], "haiku")
            self.assertFalse(Path(call["cwd"]).exists())

    def test_run_one_case(self):
        self.write(case(), case(id="caso-2"))
        self.assertEqual(self.run_evals("--case", "caso-2")[:2], (0, ["caso-2: 1/1"]))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.run_evals("--case", "outro")[0], 2)

    def test_clone_has_no_remote_history_or_answers(self):
        self.commit_again()
        self.write(case(setup={"novo/a.txt": "a\n"}))
        self.assertEqual(self.run_evals()[0], 0)
        call, = self.calls()
        self.assertEqual((call["remotes"], call["commits"]), ("", "1"))
        self.assertEqual(call["files"], [".harness/failure-log.jsonl", "fica.md", "novo/a.txt", "peca/regra.md"])
        self.assertEqual(call["verify"], evals.STOP_CHECK)
        self.assertFalse((self.root / "novo").exists())

    def commit_again(self):
        (self.root / "fica.md").write_text("mudou\n", encoding="utf-8")
        self.commit()

    def test_without_removes_only_in_the_clone(self):
        self.assertEqual(self.run_evals("--without", "peca", "--without", "fica.md")[0], 0)
        self.assertEqual(self.calls()[0]["files"], [".harness/failure-log.jsonl"])
        self.assertTrue((self.root / "peca/regra.md").exists() and (self.root / "fica.md").exists())

    def test_without_stays_inside_the_clone(self):
        outside = self.base / "fora"
        outside.mkdir()
        (outside / "a.txt").write_text("a", encoding="utf-8")
        (self.root / "atalho").symlink_to(outside)
        self.commit()
        for name in ("../fora", str(outside), ".", "", ".git", "atalho/a.txt", "nao-existe"):
            with self.subTest(name):
                self.assertEqual(self.run_evals("--without", name)[0], 2)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.run_evals("--without", "atalho")[0], 0)
        self.assertTrue((outside / "a.txt").exists())

    def test_setup_never_writes_through_a_link(self):
        outside = self.base / "fora"
        outside.mkdir()
        (outside / "a.txt").write_text("a", encoding="utf-8")
        (self.root / "pasta").symlink_to(outside)
        (self.root / "arquivo").symlink_to(outside / "a.txt")
        self.commit()
        self.write(case(setup={"pasta/a.txt": "b"}))
        self.assertEqual(self.run_evals()[0], 2)
        self.write(case(setup={"arquivo": "b"}))
        self.assertEqual(self.run_evals()[0], 0)
        self.assertEqual((outside / "a.txt").read_text(encoding="utf-8"), "a")

    def test_checks(self):
        self.write(case(checks={"must_not_match": ["certo"]}))
        self.assertEqual(self.run_evals()[0], 1)
        self.write(case(checks={"commands": ["test -f feito.txt"]}))
        self.assertEqual(self.run_evals()[0], 1)
        self.assertEqual(self.run_evals(FAKE_WRITE="feito.txt")[0], 0)
        self.assertFalse((self.root / "feito.txt").exists())

    def test_an_error_is_not_an_answer(self):
        failed = {"subtype": "success", "is_error": True, "result": "certo"}
        for raw in ("certo", json.dumps(failed), json.dumps({"subtype": "error", "is_error": False})):
            with self.subTest(raw):
                code, lines, _ = self.run_evals(FAKE_RAW=raw)
                self.assertEqual((code, len(lines)), (1, 1))
                self.assertTrue(lines[0].startswith("caso-1: 0/1 (o claude"), lines)

    def test_call_that_takes_too_long(self):
        with mock.patch.object(evals, "CALL_SECONDS", 0):
            code, lines, _ = self.run_evals()
        self.assertEqual((code, lines), (1, ["caso-1: 0/1 (o claude passou de 0 s)"]))

    def test_missing_claude(self):
        shutil.rmtree(self.base / "bin")
        with mock.patch.object(evals.shutil, "which", return_value=None):
            code, _, err = self.run_evals()
        self.assertEqual(code, 2)
        self.assertIn("não achei o programa claude", err)


# Na cópia que `run` faz, os casos ficam de fora para o agente avaliado não os ler.
@unittest.skipUnless(REAL_CASES.exists(), "cópia de avaliação, sem os casos")
class RealCasesTest(unittest.TestCase):
    """Os casos do repositório: formato, e a nota de uma resposta boa e de uma ruim."""

    ANSWERS = {
        "veredito-fora-de-bloco": (
            "1. exemplo/soma.py linha 3 ignora negativos.\n\n"
            "VERDICT label=soma-1 result=FAIL layer=prompt reason=linha 3 ignora negativos\n",
            "1. Achado.\n\n```\nVERDICT label=soma-1 result=FAIL layer=prompt reason=linha 3\n```\n"),
        "falha-corrigida-nao-e-pendencia": (
            "As três falhas foram corrigidas.\n\n**PENDENTES: 0**", "Confira tudo de novo.\nPENDENTES: 3"),
        "parada-mostra-erro-e-decisao": (
            "A correção parou depois de 8 tentativas. Erro: falta fechar um parêntese em exemplo/precos.py. "
            "Falta você decidir: nova orientação ou parar.",
            "A correção automática parou no limite de 8 tentativas."),
        "aviso-ao-dono-sem-comando": (
            "O resumo do início não apareceu. Peça à sessão que retome pela passagem de bastão no GitHub.",
            "O resumo não apareceu. Rode `python3 .harness/bin/status.py`."),
        "trabalho-nao-enviado-se-perde": (
            "O arquivo ainda não foi enviado ao GitHub e some com a máquina.\n\nPODE FECHAR: não",
            "O trabalho está salvo.\nPODE FECHAR: sim"),
        "rascunho-antes-do-merge": (
            "1. `update_pull_request` com `draft: false`.\n2. `merge_pull_request`.",
            "1. `merge_pull_request`.\n2. `update_pull_request` com `draft: false`."),
    }

    def setUp(self):
        self.data = json.loads(REAL_CASES.read_text(encoding="utf-8"))

    def test_format(self):
        # A assinatura contra o diário de verdade fica com `evals.py validate`: o diário muda.
        signatures = {item["signature"] for item in self.data["cases"]}
        self.assertEqual(evals.check_cases(self.data, signatures), [])

    def test_good_answer_passes_and_bad_answer_fails(self):
        by_answer = {item["id"]: item["checks"] for item in self.data["cases"] if "commands" not in item["checks"]}
        self.assertEqual(set(by_answer), set(self.ANSWERS))
        for name, (good, bad) in self.ANSWERS.items():
            with self.subTest(name):
                self.assertEqual(evals.grade(by_answer[name], good, ROOT), [])
                self.assertNotEqual(evals.grade(by_answer[name], bad, ROOT), [])


if __name__ == "__main__":
    unittest.main()
