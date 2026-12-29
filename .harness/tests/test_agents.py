#!/usr/bin/env python3
"""Testes dos agentes do projeto em .claude/agents/."""
import sys

sys.dont_write_bytecode = True

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".harness/bin"))

from typecheck import parse_frontmatter

GENERATOR_TOOLS = {"Read", "Edit", "Write", "Bash", "Grep", "Glob"}
EXPECTED = {
    "builder": {"tools": GENERATOR_TOOLS, "model": "opus", "effort": "high", "color": "blue",
                "memory": "project"},
    "test-writer": {"tools": GENERATOR_TOOLS, "model": "opus", "effort": "high", "color": "green",
                    "memory": "project"},
    "supervisor": {"tools": {"Read", "Grep", "Glob", "Bash"}, "model": "opus", "effort": "medium", "color": "yellow"},
}
# The form the main session reads at the end of the report.
VERDICT = re.compile(
    r"^VERDICT label=([A-Za-z0-9][A-Za-z0-9._-]{0,63}) result=(PASS|FAIL|REJECT) "
    r"layer=(prompt|context|harness|loop|graph|none) reason=(\S.*)$")


def tools(metadata):
    return {name.strip() for name in metadata["tools"].split(",")}


class AgentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agents = {path.stem: parse_frontmatter(path.read_text(encoding="utf-8"))
                      for path in (ROOT / ".claude/agents").glob("*.md")}
        cls.nodes = json.loads((ROOT / ".harness/graph.json").read_text(encoding="utf-8"))["nodes"]

    def executors(self, *types):
        return {node["executor"].removeprefix("agent:") for node in self.nodes
                if node["type"] in types and node.get("executor", "").startswith("agent:")}

    def test_frontmatter_fields_and_values(self):
        self.assertEqual(set(self.agents), set(EXPECTED))
        for name, expected in EXPECTED.items():
            with self.subTest(agent=name):
                metadata, body = self.agents[name]
                self.assertEqual(set(metadata), {"name", "description", "maxTurns", *expected})
                self.assertEqual(metadata["name"], name)
                self.assertEqual({**metadata, "tools": tools(metadata)}, {**metadata, **expected})
                self.assertIn("Não use para", metadata["description"])
                self.assertLessEqual(len(metadata["description"]), 600)
                self.assertLessEqual(len(body.strip().splitlines()), 80)
                self.assertIn("## Quando você é chamado", body)

    def test_max_turns_equal_graph_spend_cap(self):
        (loop,) = [node for node in self.nodes if node["type"] == "loop"]
        self.assertEqual({name: metadata["maxTurns"] for name, (metadata, _) in self.agents.items()},
                         loop["spendCap"]["agentMaxTurns"])

    def test_supervisor_has_no_write_tools(self):
        self.assertEqual(tools(self.agents["supervisor"][0]) & {"Edit", "Write", "NotebookEdit", "Agent"}, set())
        # A memória liga Write e Edit no agente, mesmo fora da lista de tools.
        self.assertNotIn("memory", self.agents["supervisor"][0])

    def test_generators_name_their_memory_folder(self):
        for name, (metadata, body) in self.agents.items():
            with self.subTest(agent=name):
                self.assertEqual("memory" in metadata, f"`.claude/agent-memory/{name}/`" in body)

    def test_generators_and_evaluator_are_different_agents(self):
        generators, evaluators = self.executors("task"), self.executors("evaluator")
        self.assertEqual(evaluators, {"supervisor"})
        self.assertEqual(generators & evaluators, set())

    def test_graph_executors_exist(self):
        self.assertEqual(self.executors("task", "loop", "evaluator", "gate"), set(self.agents))

    def test_supervisor_body_has_verdict_format(self):
        lines = [line for line in self.agents["supervisor"][1].splitlines() if line.startswith("VERDICT ")]
        self.assertTrue(lines)
        for line in lines:
            found = VERDICT.match(line)
            self.assertIsNotNone(found, line)
            self.assertEqual(found[3] == "none", found[2] == "PASS", line)

    def test_supervisor_body_names_tree_label(self):
        body = self.agents["supervisor"][1]
        self.assertRegex(body, r"(?m)^VERDICT label=tree result=(PASS|FAIL) ")
        self.assertIn("`tree` aceita só PASS ou FAIL", body)
        self.assertIn("git diff origin/main...HEAD", body)

    def test_supervisor_body_lists_its_commands(self):
        section = self.agents["supervisor"][1].split("## Comandos\n")[1].split("\n## ")[0]
        for command in ("bash .harness/bin/verify.sh", "git branch --show-current",
                        *(f"python3 .harness/bin/{call}" for call in (
                            "graph.py validate", "graph.py waves", "graph.py mermaid", "status.py", "snapshot.py list",
                            "snapshot.py changed <etiqueta>", "snapshot.py fingerprint", "snapshot.py delivered"))):
            self.assertIn(f"`{command}`", section)
        self.assertNotIn("discard", section)

    def test_generators_require_files_list(self):
        for name in self.executors("task"):
            with self.subTest(agent=name):
                body = self.agents[name][1]
                for label in ("RESULTADO:", "VERIFICAÇÃO:", "PENDÊNCIAS:", "FILES:"):
                    self.assertRegex(body, rf"(?m)^{label}")


if __name__ == "__main__":
    unittest.main()
