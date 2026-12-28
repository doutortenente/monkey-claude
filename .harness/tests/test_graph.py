"""Testes de .harness/bin/graph.py e do grafo do repositório."""
import contextlib
import copy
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

import graph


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


def run_graph(*args):
    return run_main(graph, *args)[:2]


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.graph = copy.deepcopy(graph.load(ROOT / ".harness/graph.json"))
        self.nodes = {node["id"]: node for node in self.graph["nodes"]}

    def remove(self, *names):
        self.graph["nodes"] = [node for node in self.graph["nodes"] if node["id"] not in names]

    def assert_invalid(self, expected):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "graph.json"
            path.write_text(json.dumps(self.graph), encoding="utf-8")
            for command in ("validate", "waves", "mermaid"):
                code, lines = run_graph(command, "--file", path)
                self.assertEqual((code, lines[0]), (1, "INVALID"))
                self.assertIn(f"erro: {expected}", lines)

    def test_repo_graph_valid(self):
        code, lines = run_graph("validate")
        self.assertEqual(code, 0)
        self.assertEqual(lines[:2], ["VALID", "Wave 1: plan"])
        self.assertEqual(graph.validate(self.graph), ([], []))
        script = [sys.executable, str(ROOT / ".harness/bin/graph.py"), "validate"]
        result = subprocess.run(script, env=clean_env(), capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout.splitlines()), (code, lines))

    def test_waves_are_parallel(self):
        self.assertEqual(graph.waves(self.graph), [
            ["plan"], ["implement", "write_tests"], ["verify_loop"], ["fresh_evaluator"], ["release_gate"],
        ])
        self.assertIn("Wave 2: implement, write_tests", run_graph("waves")[1])

    def test_mermaid_edges(self):
        code, lines = run_graph("mermaid")
        self.assertEqual((code, lines[0]), (0, "flowchart LR"))
        self.assertIn("  write_tests --> verify_loop", lines)
        self.assertIn('  fresh_evaluator -. "onFail, max 2" .-> implement', lines)
        self.assertEqual(len(lines), 9)

    def test_caps(self):
        """Os limites do grafo de verdade; o recurso F004 roda este arquivo para acusar uma mudança."""
        loop = self.nodes["verify_loop"]
        caps = [loop[key] for key in ("maxAttempts", "sameErrorLimit", "oscillationWindow")]
        caps += [loop["spendCap"][key] for key in ("maxMinutes", "maxVerifySeconds")]
        self.assertEqual(caps, [8, 3, 4, 45, 300])
        retries = {name: node["onFail"]["maxRetries"] for name, node in self.nodes.items() if "onFail" in node}
        self.assertEqual(retries, {"verify_loop": 2, "fresh_evaluator": 2})

    def test_unknown_key_is_only_a_warning(self):
        self.nodes["plan"]["color"] = "blue"
        self.assertEqual(graph.validate(self.graph), ([], ["plan: chave desconhecida: color"]))

    def test_cycle(self):
        self.nodes["implement"]["dependsOn"].append("verify_loop")
        self.assert_invalid("ciclo entre os nós: implement, verify_loop")

    def test_self_dependency(self):
        self.nodes["plan"]["dependsOn"].append("plan")
        self.assert_invalid("ciclo entre os nós: plan")

    def test_missing_dependency(self):
        self.nodes["implement"]["dependsOn"].append("nada")
        self.assert_invalid("implement: dependsOn desconhecido: nada")

    def test_missing_onfail_target(self):
        self.nodes["verify_loop"]["onFail"]["target"] = "nada"
        self.assert_invalid("verify_loop: onFail.target desconhecido: nada")

    def test_onfail_target_not_an_ancestor(self):
        self.nodes["verify_loop"]["onFail"]["target"] = "release_gate"
        self.assert_invalid("verify_loop: onFail.target release_gate não vem antes deste nó")

    def test_onfail_without_max(self):
        del self.nodes["verify_loop"]["onFail"]["maxRetries"]
        self.assert_invalid("verify_loop: onFail.maxRetries precisa ser um inteiro a partir de 1")

    def test_onfail_max_zero(self):
        self.nodes["verify_loop"]["onFail"]["maxRetries"] = 0
        self.assert_invalid("verify_loop: onFail.maxRetries precisa ser um inteiro a partir de 1")

    def test_onfail_max_true(self):
        self.nodes["verify_loop"]["onFail"]["maxRetries"] = True
        self.assert_invalid("verify_loop: onFail.maxRetries precisa ser um inteiro a partir de 1")

    def test_loop_without_caps(self):
        loop = self.nodes["verify_loop"]
        loop["maxAttempts"] = 0
        del loop["spendCap"]["maxMinutes"], loop["command"]
        self.assert_invalid("verify_loop: maxAttempts precisa ser um inteiro a partir de 1")
        self.assert_invalid("verify_loop: spendCap.maxMinutes precisa ser um inteiro a partir de 1")
        self.assert_invalid("verify_loop: laço sem command")

    def test_no_evaluator(self):
        self.remove("fresh_evaluator")
        self.nodes["release_gate"]["dependsOn"] = ["verify_loop"]
        self.assert_invalid("falta um nó evaluator")

    def test_no_gate(self):
        self.remove("release_gate")
        self.assert_invalid("falta um nó gate")

    def test_duplicate_id(self):
        self.graph["nodes"].append(dict(self.nodes["plan"]))
        self.assert_invalid("id repetido: plan")

    def test_bad_id(self):
        self.graph["nodes"].append({"id": "com espaço", "type": "task", "dependsOn": []})
        self.assert_invalid("nó 7: id ausente ou inválido: com espaço")

    def test_bad_type(self):
        self.nodes["plan"]["type"] = "step"
        self.assert_invalid("plan: type inválido: step")

    def test_evaluator_same_executor(self):
        self.nodes["fresh_evaluator"]["executor"] = "agent:builder"
        self.assert_invalid("fresh_evaluator: avaliador com o mesmo executor de implement, que ele avalia")

    def test_evaluator_same_executor_as_the_loop(self):
        self.nodes["plan"]["executor"] = "agent:planner"
        self.nodes["fresh_evaluator"]["executor"] = "main"
        self.assert_invalid("fresh_evaluator: avaliador com o mesmo executor de verify_loop, que ele avalia")

    def test_evaluator_without_executor(self):
        for value in (None, "", " "):
            with self.subTest(value=value):
                self.nodes["fresh_evaluator"]["executor"] = value
                self.assert_invalid("fresh_evaluator: avaliador precisa de executor")

    def test_bad_executor(self):
        for value in ("Builder ", "agent:Builder", "agent:", "agent:a b", "builder", "main ", 1):
            with self.subTest(value=value):
                self.nodes["implement"]["executor"] = value
                self.assert_invalid(f"implement: executor precisa ser main ou agent:<nome>, em minúsculas: {value!r}")

    def test_evaluator_not_read_only(self):
        del self.nodes["fresh_evaluator"]["readOnly"]
        self.assert_invalid("fresh_evaluator: avaliador precisa de readOnly: true")

    def test_bad_state_files(self):
        for value in (None, [], "a.json", [1], [""]):
            with self.subTest(value=value):
                self.graph["stateFiles"] = value
                self.assert_invalid("stateFiles precisa ser uma lista de textos com pelo menos um item")

    def test_duplicate_json_key(self):
        text = (ROOT / ".harness/graph.json").read_text(encoding="utf-8")
        text = text.replace('"maxAttempts": 8', '"maxAttempts": 8, "maxAttempts": 800')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "graph.json"
            path.write_text(text, encoding="utf-8")
            code, lines = run_graph("validate", "--file", path)
        self.assertEqual((code, lines[0]), (1, "INVALID"))
        self.assertIn("chave repetida no JSON: maxAttempts", lines[1])

    def test_evaluator_without_fresh_context(self):
        self.nodes["fresh_evaluator"]["freshContext"] = False
        self.assert_invalid("fresh_evaluator: avaliador precisa de freshContext: true")

    def test_gate_without_evaluator(self):
        self.nodes["release_gate"]["dependsOn"] = ["verify_loop"]
        self.assert_invalid("release_gate: portão sem avaliador antes dele")

    def test_gate_without_human_approval(self):
        self.nodes["release_gate"]["approval"] = "auto"
        self.assert_invalid('release_gate: portão precisa de approval: "human"')

    def test_malformed_graphs_do_not_crash(self):
        for data in ([], {}, {"version": True, "nodes": [1]}, {"version": 1, "nodes": [{"id": [], "type": []}]},
                     {"version": 1, "nodes": [{"id": "a", "type": "gate", "dependsOn": [[]], "onFail": 1}]}):
            with self.subTest(data=data):
                self.assertTrue(graph.validate(data)[0])

    def test_unreadable_file(self):
        code, lines = run_graph("validate", "--file", "/nao/existe.json")
        self.assertEqual((code, lines[0]), (1, "INVALID"))


if __name__ == "__main__":
    unittest.main()
