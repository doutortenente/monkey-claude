"""Testes da memória do projeto: CLAUDE.md e .claude/rules/."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / ".harness/bin"))

from typecheck import parse_frontmatter

RULES = ("delivery.md", "harness-maintenance.md", "harness.md")
SPAN = re.compile(r"`([^`\n]+)`")
PATH = re.compile(r"(?<![\w/.])(\.(?:harness|claude)/[\w./*-]*|\.mcp\.json)")
# Se for citado: nunca entra no repositório.
IGNORED = ".claude/settings.local.json"


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def memory_files():
    names = ["CLAUDE.md"] + [f".claude/rules/{name}" for name in RULES]
    return {name: read(name) for name in names}


def clean_env():
    return {
        k: v for k, v in os.environ.items()
        if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"
    }


class MemoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = memory_files()
        cls.claude = cls.files["CLAUDE.md"]
        cls.spans = [(name, span) for name, text in cls.files.items() for span in SPAN.findall(text)]

    def test_claude_md_under_4096_bytes(self):
        self.assertLess(len(self.claude.encode("utf-8")), 4096)
        self.assertLessEqual(len(self.claude.splitlines()), 80)

    def test_rule_sizes(self):
        for name, limit in (("harness.md", 40), ("delivery.md", 45), ("harness-maintenance.md", 40)):
            with self.subTest(name=name):
                self.assertLessEqual(len(self.files[f".claude/rules/{name}"].splitlines()), limit)

    def test_abofles_block_verbatim(self):
        self.assertIn("\n## abofles overrides\n\n- Agents = auto\n", self.claude)
        self.assertEqual(self.claude.count("abofles"), 1)

    def test_no_import(self):
        for name, text in self.files.items():
            with self.subTest(name=name):
                self.assertNotRegex(text, r"(^|\s)@[\w~./]")

    def test_verify_command_and_handoff_path_present(self):
        for expected in ("`bash .harness/bin/verify.sh`", "`.harness/progress.md`", "`handoff`"):
            self.assertIn(expected, self.claude)

    def test_cited_paths_exist(self):
        cited = {(name, path) for name, span in self.spans for path in PATH.findall(span)}
        self.assertGreater(len(cited), 20)
        for name, path in sorted(cited):
            with self.subTest(file=name, path=path):
                if path == IGNORED:
                    self.assertIn(path, read(".gitignore").splitlines())
                elif "*" in path:
                    self.assertTrue(list(ROOT.glob(path)), f"nada combina com {path}")
                else:
                    self.assertTrue((ROOT / path).exists(), f"{path} não existe")

    def test_cited_commands_exist(self):
        helps = {}
        for name, span in self.spans:
            found = re.match(r"(?:python3|bash) (\.harness/bin/[\w.]+) ([\w-]+)", span)
            if not found:
                continue
            script, word = found.groups()
            if script not in helps:
                runner = "bash" if script.endswith(".sh") else sys.executable
                helps[script] = subprocess.run(
                    [runner, str(ROOT / script), "--help"], env=clean_env(), capture_output=True, text=True, check=True
                ).stdout
            with self.subTest(file=name, command=span):
                self.assertIn(word, helps[script])
        self.assertGreaterEqual(len(helps), 4)

    def test_cited_skills_commands_and_agents_exist(self):
        everything = "\n".join(self.files.values())
        skills = set(re.findall(r"skill `([\w-]+)`", everything, re.IGNORECASE))
        self.assertEqual(skills, {"handoff", "run-graph", "attribute-failure", "browser-test"})
        wanted = [f".claude/skills/{name}/SKILL.md" for name in skills]
        wanted += [f".claude/commands/{name}.md" for name in re.findall(r"`/(harness-[\w-]+)`", everything)]
        wanted += [f".claude/agents/{name}.md" for name in ("builder", "test-writer", "supervisor")]
        for path in wanted:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file(), f"{path} não existe")

    def test_rules_frontmatter(self):
        self.assertEqual(sorted(path.name for path in (ROOT / ".claude/rules").rglob("*.md")), list(RULES))
        for name in ("harness.md", "delivery.md"):
            self.assertTrue(self.files[f".claude/rules/{name}"].startswith("# "), name)
        metadata, body = parse_frontmatter(self.files[".claude/rules/harness-maintenance.md"])
        self.assertEqual(metadata, {"paths": [".claude/**", ".harness/**", ".mcp.json"]})
        self.assertTrue(body.strip())

    def test_limits_in_prose_equal_graph(self):
        nodes = {node["id"]: node for node in json.loads(read(".harness/graph.json"))["nodes"]}
        loop, text = nodes["verify_loop"], self.files[".claude/rules/harness.md"]
        cap = loop["spendCap"]
        expected = [
            f"{loop['maxAttempts']} tentativas",
            f"{loop['sameErrorLimit']} erros iguais",
            "vaivém " + "-".join("ABABABAB"[:loop["oscillationWindow"]]) + " ",
            f"{cap['maxMinutes']} minutos",
            f"{cap['maxVerifySeconds']} segundos por verificação",
        ]
        expected += [f"`{agent}` {turns}" for agent, turns in cap["agentMaxTurns"].items()]
        expected += [f"pode acontecer {node['onFail']['maxRetries']} vezes" for node in nodes.values() if "onFail" in node]
        for phrase in expected:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_rule_and_skill_do_not_repeat(self):
        seen = {}
        paths = [ROOT / name for name in self.files] + sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
        for path in paths:
            for line in {line.strip() for line in path.read_text(encoding="utf-8").splitlines()}:
                if len(line) > 60:
                    self.assertNotIn(line, seen, f"{path.name} repete {seen.get(line)}")
                    seen[line] = path.name

    def test_no_personal_data(self):
        # Só o harness: uma aplicação futura pode usar essas palavras com razão.
        listing = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z", "CLAUDE.md", ".claude", ".harness"],
            cwd=ROOT, env=clean_env(), capture_output=True, text=True, check=True,
        ).stdout
        names = {name for name in listing.split("\0") if name and (ROOT / name).is_file()}
        self.assertLessEqual({*self.files, ".harness/progress.md", ".claude/hooks/stop_verify.py"}, names)
        for name in sorted(names):
            data = (ROOT / name).read_bytes()
            if b"\0" in data:
                continue
            text = data.decode("utf-8")
            with self.subTest(name=name):
                # example.invalid é um endereço reservado, que não é de ninguém.
                self.assertNotRegex(text, r"[\w.+-]+@(?!example\.invalid\b)[\w-]+\.\w+")
                self.assertNotRegex(text, re.compile(r"\bDr\.|\bm[ée]dic[oa]|\bphysician", re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
