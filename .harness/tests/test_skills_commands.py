#!/usr/bin/env python3
"""Testes das skills e dos comandos do projeto, e dos comandos do harness que os textos citam."""
import sys

sys.dont_write_bytecode = True

import os
import re
import shlex
import subprocess
import unittest
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".harness/bin"))

from typecheck import parse_frontmatter

SKILLS = {"run-graph", "attribute-failure", "handoff", "browser-test"}
COMMANDS = {"harness-verify", "harness-status"}
BUNDLED = {"verify", "run", "debug", "loop"}
SPAN = re.compile(r"`((?:bash|python3) \.harness/bin/[^`\n]+)`")
INJECTED = re.compile(r"(?m)^!`([^`\n]+)`$")


def clean_env():
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"}


@lru_cache(maxsize=None)
def help_text(*command):
    """The --help of a script or subcommand, or None when it is refused."""
    done = subprocess.run([*command, "--help"], cwd=ROOT, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env=clean_env())
    return done.stdout if done.returncode == 0 else None


def problem_with(command):
    """Why a cited command could not run, or None."""
    words = shlex.split(command.removesuffix(" || true"))
    program, words = words[:2], words[2:]
    if not (ROOT / program[1]).is_file():
        return "script inexistente"
    if words and not words[0].startswith("-"):
        program.append(words.pop(0))
    usage = help_text(*program)
    if usage is None:
        return "subcomando recusado"
    missing = [w for w in words if w.startswith("-") and not re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", usage)]
    return f"opção inexistente: {', '.join(missing)}" if missing else None


class SkillsCommandsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load(pattern):
            return {path: parse_frontmatter(path.read_text(encoding="utf-8")) for path in ROOT.glob(pattern)}
        cls.skills = load(".claude/skills/*/SKILL.md")
        cls.commands = load(".claude/commands/**/*.md")
        cls.agents = load(".claude/agents/*.md")

    def test_frontmatter(self):
        for path, (metadata, body) in self.skills.items():
            with self.subTest(skill=path.parent.name):
                self.assertEqual(set(metadata), {"name", "description"})
                self.assertLessEqual(len(body.strip().splitlines()), 120)
        for path, (metadata, _) in self.commands.items():
            with self.subTest(command=path.stem):
                self.assertEqual(set(metadata), {"description", "disable-model-invocation", "allowed-tools"})
                self.assertIs(metadata["disable-model-invocation"], True)

    def test_names_match_directories_and_do_not_collide(self):
        self.assertEqual({path.parent.name for path in self.skills}, SKILLS)
        for path, (metadata, _) in self.skills.items():
            self.assertEqual(metadata["name"], path.parent.name)
        names = [path.parent.name for path in self.skills] + [path.stem for path in self.commands]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names) & BUNDLED, set())

    def test_only_two_commands(self):
        self.assertEqual({path.stem for path in self.commands}, COMMANDS)

    def test_commands_do_not_send_work_to_the_owner(self):
        bodies = {path.stem: body for path, (_, body) in self.commands.items()}
        for name in COMMANDS:
            with self.subTest(command=name):
                self.assertIn("Não pedir ao dono que leia código, revise arquivo ou rode comando", bodies[name])
        for text in ('Em cada falha, ler a linha "feito:"', "foi corrigido, não recomendar conferir de novo",
                     "pendente (aguardando o dono, devolvido, descarte pendente), contar isso ao dono como pendência",
                     "Reescrever cada falha em palavras comuns; termo como push, merge ou veredito só com explicação",
                     'A linha "recursos do harness conferidos" conta as partes do harness que têm checagem própria; '
                     "não é a contagem de testes"):
            self.assertIn(text, bodies["harness-status"])

    def test_descriptions_have_triggers_and_size(self):
        for path, (metadata, _) in self.skills.items():
            with self.subTest(skill=path.parent.name):
                description = metadata["description"]
                self.assertGreaterEqual(len(re.findall(r"'[^']+'", description)), 2)
                self.assertIn("Esta skill deve ser usada quando", description)
                self.assertIn("Não serve para", description)
                self.assertNotRegex(description, "[<>]")
                self.assertTrue(100 <= len(description) <= 1024, len(description))
        for path, (metadata, _) in self.commands.items():
            self.assertLess(len(metadata["description"]), 60)

    def test_every_harness_command_cited_exists(self):
        for path, (_, body) in {**self.skills, **self.commands, **self.agents}.items():
            cited = SPAN.findall(body)
            self.assertTrue(cited, path)
            # Every mention of a script is a full command in backticks, so none escapes this check.
            self.assertEqual(len(re.findall(r"\.harness/bin/", body)), len(cited), path)
            for command in cited:
                with self.subTest(file=path.name, command=command):
                    self.assertIsNone(problem_with(command))

    def test_the_command_check_catches_mistakes(self):
        for command in ("python3 .harness/bin/nada.py", "python3 .harness/bin/graph.py desenhar",
                        "python3 .harness/bin/snapshot.py discard x --scope src", "bash .harness/bin/verify.sh --fast"):
            self.assertIsNotNone(problem_with(command), command)

    def test_injected_lines_end_with_or_true_and_are_preapproved(self):
        expected = {
            "harness-verify": ["bash .harness/bin/verify.sh --report"],
            "harness-status": ["python3 .harness/bin/status.py", "python3 .harness/bin/graph.py validate"]}
        for path, (metadata, body) in self.commands.items():
            with self.subTest(command=path.stem):
                injected = INJECTED.findall(body)
                self.assertEqual(injected, [f"{command} || true" for command in expected[path.stem]])
                self.assertEqual(body.count("!`"), len(injected))
                approved = re.findall(r"Bash\(([^)]*)\)", metadata["allowed-tools"])
                self.assertEqual(approved, [*expected[path.stem], "true"])


if __name__ == "__main__":
    unittest.main()
