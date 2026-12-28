"""Testes de .harness/bin/failure_log.py, com o diário num arquivo temporário."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / ".harness/bin"))

import failure_log


def clean_env():
    return {
        k: v for k, v in os.environ.items()
        if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"
    }


def run_main(module, *args, **extra_env):
    """Roda module.main() neste processo: (código de saída, linhas do stdout, stderr)."""
    out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
    with mock.patch.object(sys, "argv", [module.__file__, *map(str, args)]), \
            mock.patch.dict(os.environ, {**clean_env(), **extra_env}, clear=True), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = module.main()
        except SystemExit as stop:
            code = stop.code
    out.flush()
    return code, out.buffer.getvalue().decode("utf-8").splitlines(), err.getvalue()


class FailureLogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Path(tmp.name) / "failure-log.jsonl"

        self.env = {"HARNESS_FAILURE_LOG": str(self.ledger), "HARNESS_NOW": "1767225600"}

    def run_log(self, *args):
        return run_main(failure_log, *args, **self.env)[:2]

    def add(self, node="verify_loop", layer="loop", summary="parou", action="esperar", *extra):
        return self.run_log("add", "--node", node, "--layer", layer, "--summary", summary, "--action", action, *extra)

    def entries(self):
        return [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines()]

    def test_add_then_validate(self):
        self.assertEqual(self.add(), (0, ["registrado: 2026-01-01T00:00:00Z loop verify_loop"]))
        self.assertEqual(self.add("none", "prompt", "ação", "b", "--session", "s1", "--signature", "abc")[0], 0)
        self.assertEqual(self.run_log("validate"), (0, ["diário: ok (2 linhas)"]))
        first, second = self.entries()
        self.assertEqual(list(first), ["ts", "session", "node", "layer", "signature", "summary", "action"])
        self.assertEqual(first["session"], "manual")
        self.assertRegex(first["signature"], r"^[0-9a-f]{16}$")
        self.assertEqual((second["session"], second["signature"], second["summary"]), ("s1", "abc", "ação"))

    def test_unknown_layer_exit_2(self):
        self.assertEqual(self.add(layer="sorte")[0], 2)
        self.assertFalse(self.ledger.exists())

    def test_unknown_node_exit_2(self):
        self.assertEqual(self.add(node="nada")[0], 2)
        self.assertFalse(self.ledger.exists())

    def test_empty_summary_exit_2(self):
        self.assertEqual(self.add(summary=" \n ")[0], 2)

    def test_multiline_summary_collapsed_and_cut(self):
        self.add(summary="um\n  dois\ttrês", action="x" * 600)
        entry, = self.entries()
        self.assertEqual(entry["summary"], "um dois três")
        self.assertEqual(len(entry["action"]), 500)
        self.assertEqual(self.run_log("validate")[0], 0)

    def test_corrupt_line_found_with_its_number(self):
        self.add()
        good = self.entries()[0]
        bad_lines = {
            "não é JSON": "{cortada",
            "as chaves": json.dumps({"ts": good["ts"]}),
            "ts precisa": json.dumps({**good, "ts": "ontem"}),
            "camada desconhecida": json.dumps({**good, "layer": "sorte"}),
            "nó com id inválido": json.dumps({**good, "node": "com espaço"}),
            "summary precisa": json.dumps({**good, "summary": "a\nb"}),
            "action passa de": json.dumps({**good, "action": "x" * 501}),
        }
        for expected, line in bad_lines.items():
            with self.subTest(expected):
                self.ledger.write_text(f"{json.dumps(good)}\n{line}\n{json.dumps(good)}\n", encoding="utf-8")
                code, lines = self.run_log("validate")
                self.assertEqual((code, len(lines)), (1, 1))
                self.assertTrue(lines[0].startswith(f"linha 2: {expected}"), lines)

    def test_node_that_left_the_graph_still_validates(self):
        self.add()
        line = json.dumps({**self.entries()[0], "node": "etapa_antiga"})
        self.ledger.write_text(line + "\n", encoding="utf-8")
        self.assertEqual(self.run_log("validate"), (0, ["diário: ok (1 linhas)"]))
        self.assertEqual(self.add(node="etapa_antiga")[0], 2)

    def test_script_in_its_own_process(self):
        script = [sys.executable, str(ROOT / ".harness/bin/failure_log.py")]
        self.add()
        result = subprocess.run(
            [*script, "tail"], env={**clean_env(), **self.env}, capture_output=True, text=True
        )
        self.assertEqual((result.returncode, result.stdout.splitlines()), self.run_log("tail"))

    def test_add_after_a_cut_line_keeps_the_new_line_whole(self):
        self.ledger.write_text("{cortada", encoding="utf-8")
        self.add()
        code, lines = self.run_log("validate")
        self.assertEqual((code, len(lines)), (1, 1))
        self.assertTrue(lines[0].startswith("linha 1: "))

    def test_tail(self):
        self.assertEqual(self.run_log("tail"), (0, ["sem falhas registradas"]))
        self.ledger.write_text("", encoding="utf-8")
        self.assertEqual(self.run_log("tail"), (0, ["sem falhas registradas"]))
        for number in range(5):
            self.add(summary=f"falha {number}")
        self.assertEqual(len(self.run_log("tail")[1]), 6)
        self.assertEqual(self.run_log("tail", "-n", "1")[1], [
            "2026-01-01T00:00:00Z [loop] verify_loop: falha 4", "  feito: esperar",
        ])
        self.assertEqual(self.run_log("tail", "-n", "0")[0], 2)


if __name__ == "__main__":
    unittest.main()
