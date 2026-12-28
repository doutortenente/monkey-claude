#!/usr/bin/env python3
"""Testes de .harness/bin/loop_guard.py em um projeto temporário."""
import sys

sys.dont_write_bytecode = True

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))

import loop_guard

GRAPH = {
    "version": 1,
    "name": "delivery",
    "stateFiles": [".harness/features.json", ".harness/progress.md", ".harness/failure-log.jsonl"],
    "nodes": [
        {"id": "plan", "type": "task", "dependsOn": [], "executor": "main"},
        {"id": "implement", "type": "task", "dependsOn": ["plan"], "executor": "agent:builder"},
        {"id": "write_tests", "type": "task", "dependsOn": ["plan"], "executor": "agent:test-writer"},
        {"id": "verify_loop", "type": "loop", "dependsOn": ["implement", "write_tests"], "executor": "main",
         "command": "bash .harness/bin/verify.sh",
         "maxAttempts": 8, "sameErrorLimit": 3, "oscillationWindow": 4,
         "spendCap": {"maxMinutes": 45, "maxVerifySeconds": 120,
                      "agentMaxTurns": {"builder": 60, "test-writer": 60, "supervisor": 40}},
         "onFail": {"target": "implement", "maxRetries": 2}},
        {"id": "fresh_evaluator", "type": "evaluator", "dependsOn": ["verify_loop"],
         "executor": "agent:supervisor", "freshContext": True, "readOnly": True,
         "onFail": {"target": "implement", "maxRetries": 2}},
        {"id": "release_gate", "type": "gate", "dependsOn": ["fresh_evaluator"], "approval": "human"},
    ],
}
ERRORS = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]


def clean_env():
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"}


class LoopGuardTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "repo"
        self.state = Path(folder.name).resolve() / "state"
        (self.root / ".harness").mkdir(parents=True)
        self.write_graph(GRAPH)

    def write_graph(self, graph):
        (self.root / ".harness/graph.json").write_text(json.dumps(graph), encoding="utf-8")

    def run_guard(self, *args, text="", now=1_000_000):
        """One command, run by the script's own main() in this process: a new Python each time is slow."""
        env = {**clean_env(), "HARNESS_STATE_DIR": str(self.state), "HARNESS_NOW": str(now)}
        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out),
              contextlib.redirect_stderr(err), mock.patch.object(loop_guard, "repo_root", return_value=self.root),
              mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode("utf-8"))))):
            try:
                code = loop_guard.main(args)
            except SystemExit as stop:
                code = stop.code
        return subprocess.CompletedProcess(args, code, out.getvalue(), err.getvalue())

    def ok(self, *args, **kwargs):
        done = self.run_guard(*args, **kwargs)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.count("\n"), 1)
        return json.loads(done.stdout)

    def fail_with(self, text, **kwargs):
        return self.ok("record", "--run", "r", "--result", "fail", text=text, **kwargs)

    def test_script_finds_its_own_project(self):
        """The real script, as a command, from another folder and with the default state folder."""
        (self.root / ".harness/bin").mkdir()
        for name in ("loop_guard.py", "snapshot.py"):
            shutil.copy2(BIN / name, self.root / ".harness/bin" / name)

        def command(*args, text=""):
            return subprocess.run([sys.executable, str(self.root / ".harness/bin/loop_guard.py"), *args], input=text,
                                  capture_output=True, text=True, env=clean_env(), cwd=self.root.parent)
        done = command("record", "--run", "r", "--result", "fail", text="erro ção")
        self.assertEqual((done.returncode, json.loads(done.stdout)["decision"]), (0, "retry"), done.stderr)
        self.assertTrue((self.root / ".harness/.state/loop-r.json").is_file())
        codes = [command("edge", "verify_loop", "--run", "r").returncode for _ in range(3)]
        self.assertEqual(codes, [0, 0, 3])
        self.assertEqual(command("edge", "nada", "--run", "r").returncode, 1)
        self.assertEqual(command("show", "--run", "a/b").returncode, 2)

    def test_halts_at_attempt_8(self):
        for number, error in enumerate(ERRORS[:7], 1):
            answer = self.fail_with(f"error: {error}")
            self.assertEqual((answer["decision"], answer["cause"], answer["attempt"]), ("retry", None, number))
        answer = self.fail_with(f"error: {ERRORS[7]}")
        self.assertEqual((answer["decision"], answer["cause"]), ("halt", "max_attempts"))
        self.assertEqual((answer["attempt"], answer["maxAttempts"]), (8, 8))

    def test_three_identical_halts(self):
        self.assertEqual(self.fail_with("other")["decision"], "retry")
        self.assertEqual(self.fail_with("boom")["decision"], "retry")
        self.assertEqual(self.fail_with("boom")["decision"], "retry")
        answer = self.fail_with("boom")
        self.assertEqual((answer["decision"], answer["cause"], answer["attempt"]), ("halt", "same_error", 4))

    def test_same_error_with_other_line_numbers_and_times_is_identical(self):
        first = (f"\x1b[31mFAIL\x1b[0m {self.root}/a.py:12:5: bad\n  File \"/tmp/abc/x.py\", line 12\n"
                 "2026-12-28T14:00:01Z 14:00:01 object at 0x7f00aa commit 228994bfe\n"
                 "Ran 52 tests in 1.23s (12 ms)\n")
        second = (f"FAIL {self.root}/a.py:340:17: bad\n\n File \"/tmp/zz9/fundo/x.py\",   line 7\n"
                  "2027-01-02T03:04:05.123+00:00 23:59:58 object at 0x55be01 commit 0123456789abcdef\n"
                  "Ran 1 test in 0.004s (7 ms)\n")
        one, two = self.fail_with(first), self.fail_with(second)
        self.assertRegex(one["signature"], r"^[0-9a-f]{16}$")
        self.assertEqual(one["signature"], two["signature"])
        self.assertEqual(self.fail_with(first)["cause"], "same_error")

    def test_long_numbers_are_not_hidden(self):
        texts = [f"AssertionError: 1234567 != {n}" for n in ("7654321", "1111111")]
        self.assertEqual(len({self.fail_with(text)["signature"] for text in texts}), 2)
        commits = [f"commit {sha} sumiu" for sha in ("228994b", "1234567e")]
        self.assertEqual(len({self.fail_with(text)["signature"] for text in commits}), 1)

    def test_temp_folder_is_hidden_but_not_the_file_name(self):
        def mark(path):
            return self.fail_with(f"FileNotFoundError: '{path}'")["signature"]
        self.assertEqual(mark("/tmp/tmpab12cd_9/repo/a.py"), mark("/tmp/outra/a.py"))
        self.assertNotEqual(mark("/tmp/outra/a.py"), mark("/tmp/outra/b.py"))
        self.assertNotEqual(mark("/tmp/a.py"), mark("/tmp/b.py"))
        self.assertEqual(mark("/tmp/tmpab12cd_9"), mark("/tmp/tmpzz99yy00"))

    def test_different_errors_have_different_signatures(self):
        texts = ["AssertionError: 5 != 3", "AssertionError: 5 != 4", "a.py:1: undefined name", "b.py:1: undefined name"]
        self.assertEqual(len({self.fail_with(text)["signature"] for text in texts}), 4)

    def test_abab_halts(self):
        decisions = [self.fail_with(text)["cause"] for text in ("A", "B", "A", "B")]
        self.assertEqual(decisions, [None, None, None, "oscillation"])

    def test_aabb_does_not_oscillate(self):
        self.assertEqual([self.fail_with(text)["cause"] for text in ("A", "A", "B", "B")], [None] * 4)

    def test_spend_minutes_with_HARNESS_NOW(self):
        start = 1_000_000
        self.assertEqual(self.fail_with("A", now=start)["decision"], "retry")
        self.assertEqual(self.fail_with("B", now=start + 45 * 60)["decision"], "retry")
        answer = self.fail_with("C", now=start + 45 * 60 + 1)
        self.assertEqual((answer["decision"], answer["cause"]), ("halt", "spend_minutes"))

    def test_pass_resets_attempts_keeps_edges(self):
        self.fail_with("A")
        self.ok("edge", "verify_loop", "--run", "r")
        answer = self.ok("record", "--run", "r", "--result", "pass", text="tudo certo")
        self.assertEqual((answer["decision"], answer["cause"]), ("pass", None))
        state = self.ok("show", "--run", "r")
        self.assertEqual((state["attempts"], state["signatures"], state["startedAt"]), (0, [], None))
        self.assertEqual(state["edges"], {"verify_loop": 1})

    def test_reset_keeps_edges_unless_asked(self):
        self.fail_with("A")
        self.ok("edge", "verify_loop", "--run", "r")
        self.assertEqual(self.run_guard("reset", "--run", "r").stdout, '{"reset":true}\n')
        state = self.ok("show", "--run", "r")
        self.assertEqual((state["attempts"], state["edges"]), (0, {"verify_loop": 1}))
        self.ok("reset", "--run", "r", "--edges")
        self.assertEqual(self.ok("show", "--run", "r")["edges"], {})

    def test_runs_are_independent(self):
        self.fail_with("A")
        self.assertEqual(self.ok("show", "--run", "outra")["attempts"], 0)

    def test_edge_refuses_third_traversal_exit_3(self):
        for count in (1, 2):
            self.assertEqual(self.ok("edge", "verify_loop", "--run", "r"), {
                "decision": "go", "node": "verify_loop", "target": "implement", "count": count, "maxRetries": 2})
        for _ in range(2):
            done = self.run_guard("edge", "verify_loop", "--run", "r")
            self.assertEqual(done.returncode, 3)
            answer = json.loads(done.stdout)
            self.assertEqual((answer["decision"], answer["count"]), ("stop", 2))
        self.assertEqual(self.ok("edge", "fresh_evaluator", "--run", "r")["count"], 1)

    def test_edge_unknown_node_exit_1(self):
        for node in ("nada", "plan"):
            done = self.run_guard("edge", node, "--run", "r")
            self.assertEqual((done.returncode, done.stdout), (1, ""))
            self.assertIn(node, done.stderr)

    def test_caps_come_from_graph_json(self):
        graph = copy.deepcopy(GRAPH)
        node = graph["nodes"][3]
        node.update(maxAttempts=3, sameErrorLimit=2, onFail={"target": "plan", "maxRetries": 1})
        node["spendCap"]["maxMinutes"] = 1
        self.write_graph(graph)
        self.fail_with("A")
        self.assertEqual(self.fail_with("A")["cause"], "same_error")
        self.assertEqual(self.fail_with("B")["cause"], "max_attempts")
        self.ok("reset", "--run", "r")
        self.fail_with("A", now=1_000_000)
        self.assertEqual(self.fail_with("B", now=1_000_061)["cause"], "spend_minutes")
        self.assertEqual(self.ok("edge", "verify_loop", "--run", "r")["target"], "plan")
        self.assertEqual(self.run_guard("edge", "verify_loop", "--run", "r").returncode, 3)

    def test_missing_graph_or_cap_exit_1(self):
        graph = copy.deepcopy(GRAPH)
        del graph["nodes"][3]["maxAttempts"]
        self.write_graph(graph)
        done = self.run_guard("record", "--run", "r", "--result", "fail", text="A")
        self.assertEqual(done.returncode, 1)
        self.assertIn("maxAttempts", done.stderr)
        (self.root / ".harness/graph.json").unlink()
        self.assertEqual(self.run_guard("record", "--run", "r", "--result", "fail", text="A").returncode, 1)

    def test_bad_run_id_exit_2(self):
        for run in ("../x", "a b", "", "x" * 81, "a/b", "a\n"):
            with self.subTest(run=run):
                self.assertEqual(self.run_guard("show", "--run", run).returncode, 2)
        self.assertFalse(self.state.exists())

    def test_corrupt_state_counts_as_empty_and_is_kept_aside(self):
        path = self.state / "loop-r.json"
        for number, content in enumerate(('{"attempts": 7, "sig', "[]", '{"attempts":"7","signatures":[],"edges":{}}')):
            with self.subTest(content=content):
                self.state.mkdir(exist_ok=True)
                path.write_text(content, encoding="utf-8")
                self.assertEqual(self.ok("show", "--run", "r")["attempts"], 0)
                self.assertEqual(self.fail_with("A", now=number * 86400)["attempt"], 1)
                kept = self.state / f"loop-r.json.corrupt-1970010{number + 1}T000000Z"
                self.assertEqual(kept.read_text(encoding="utf-8"), content)
                self.assertEqual(self.ok("show", "--run", "r")["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
