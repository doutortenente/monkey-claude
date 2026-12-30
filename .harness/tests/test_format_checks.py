"""Testes de .harness/bin/lint.py e .harness/bin/typecheck.py."""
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

import graph
import lint
import typecheck
from typecheck import parse_frontmatter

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


AGENTS = {
    f".claude/agents/{name}.md": f"---\nname: {name}\ndescription: x\n---\n"
    for name in ("builder", "test-writer", "supervisor")
}


class RepoTest(unittest.TestCase):
    module = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        for name, content in {**RECORDS, **AGENTS}.items():
            self.write(name, content)
        for module in (lint, graph):
            patch = mock.patch.object(module, "repo_root", return_value=self.repo)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        return path

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=clean_env(), check=True, capture_output=True)

    def run_script(self, *args):
        code, lines, errors = run_main(self.module, *args)
        self.assertEqual(errors, "")
        return code, lines

    def run_copied_script(self, *args):
        """O script de verdade, em outro processo, dentro do repositório temporário."""
        for name in ("lint.py", "typecheck.py", "graph.py", "failure_log.py"):
            self.write(f".harness/bin/{name}", (ROOT / ".harness/bin" / name).read_bytes())
        result = subprocess.run(
            [sys.executable, f".harness/bin/{Path(self.module.__file__).name}", *args],
            cwd=self.repo, env=clean_env(), capture_output=True, text=True,
        )
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout.splitlines()

    def assert_problem(self, expected, *args):
        code, lines = self.run_script(*args)
        self.assertEqual(code, 1, lines)
        self.assertTrue([line for line in lines if line.startswith(expected)], lines)
        self.assertRegex(lines[-1], r": \d+ problema\(s\)$")


class LintTest(RepoTest):
    module = lint

    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "claude/x")

    def test_syntax_error_has_line(self):
        self.write("app.py", "x = 1\ny = (\n")
        self.assert_problem("app.py:2: erro de sintaxe em Python")

    def test_bad_shell(self):
        self.write("run.sh", "echo a\nif true; then\n  )\nfi\n")
        self.assert_problem("run.sh:3: erro de sintaxe em shell")

    def test_conflict_marker(self):
        self.write("nota.md", "a\n" + "<" * 7 + " HEAD\nb\n=======\nc\n" + ">" * 7 + " outro\n")
        self.assert_problem("nota.md:2: marca de conflito")
        self.assert_problem("nota.md:6: marca de conflito")

    def test_secret_filename(self):
        for name in (".env", ".env.local", "chave.pem", "chave.key", "id_rsa", "id_ed25519.bak", "secrets/a.txt"):
            with self.subTest(name=name):
                path = self.write(name, "conteudo-que-nao-pode-aparecer\n")
                code, lines = self.run_script(path)
                self.assertEqual(code, 1)
                self.assertTrue(lines[0].startswith(f"{name}:1: nome de arquivo secreto"), lines)
                self.assertNotIn("conteudo-que-nao-pode-aparecer", "\n".join(lines))
        self.assertEqual(self.run_script(self.write("env.example", "TOKEN=\n"))[0], 0)

    def test_third_party_import(self):
        self.write(".harness/tests/test_a.py", "import os\nimport graph\nimport requests.api\n")
        self.assert_problem(".harness/tests/test_a.py:3: módulo de fora da biblioteca padrão: requests")
        code, lines = self.run_script(self.write("app/main.py", "import requests\n"))
        self.assertEqual(code, 0, lines)

    def test_bytecode_line_required_in_scripts(self):
        self.write(".claude/hooks/a.py", "import sys\n")
        self.assert_problem(".claude/hooks/a.py:1: falta sys.dont_write_bytecode")

    def test_text_hygiene(self):
        cases = {
            "sem fim": ("a.txt", "a\nb", "a.txt:2: falta a quebra de linha"),
            "crlf": ("b.txt", "a\r\n", "b.txt:1: quebra de linha do Windows"),
            "espaco": ("c.txt", "a\nb \n", "c.txt:2: espaço no fim"),
            "tab": ("d.py", "if 1:\n\tx = 1\n", "d.py:2: tabulação no recuo"),
        }
        for label, (name, content, expected) in cases.items():
            with self.subTest(label):
                self.assert_problem(expected, self.write(name, content))
        for name, content in (("vazio.txt", ""), ("quebra.md", "linha  \n"), ("imagem.bin", b"\0\r\n ")):
            with self.subTest(name):
                self.assertEqual(self.run_script(self.write(name, content))[0], 0)

    def test_missing_path_is_a_problem(self):
        self.assert_problem("nao-existe.py:1: arquivo não encontrado", self.repo / "nao-existe.py")

    def test_tracked_state_or_cache_is_a_problem(self):
        names = (".harness/.state/last-pass.json", "app/__pycache__/a.txt")
        self.write(".gitignore", ".harness/.state/\n__pycache__/\n")
        for name in names:
            self.write(name, "{}\n")
        self.assertEqual(self.run_script()[0], 0)
        self.git("add", "-f", *names)
        for name in names:
            self.assert_problem(f"{name}:1: estado ou cache local não entra no git")
        (self.repo / names[0]).unlink()
        self.assert_problem(f"{names[0]}:1: estado ou cache local não entra no git")

    def test_json_is_parsed(self):
        self.write("dados/a.json", '{"a": 1}\n')
        self.write("dados/b.jsonl", '{"a": 1}\n[2]\n')
        self.write("vazio.jsonl", "")
        self.assertEqual(self.run_script()[0], 0)
        self.write("dados/a.json", '{\n"a": 1,\n"b" 2\n}\n')
        self.write("dados/b.jsonl", '{"a": 1}\n{"a"\n\n[2]\n')
        self.assert_problem("dados/a.json:3: JSON inválido")
        self.assert_problem("dados/b.jsonl:2: JSON inválido")
        self.assert_problem("dados/b.jsonl:3: JSON inválido")
        self.assertEqual(self.run_script()[1][-1], "lint: 3 problema(s)")

    def test_json_with_comments_is_accepted(self):
        path = self.write("tsconfig.json", '{\n  // comentário, com "aspas"\n  "a": "https://x.invalid/*b*/,]", /* um\n'
                                           '  dois */\n  "b": [1, 2,],\n}\n')
        self.assertEqual(self.run_script(path), (0, ["lint: ok (1 arquivos)"]))
        for name in ("app/tsconfig.base.json", "jsconfig.json", "a.jsonc", ".vscode/settings.json",
                     "app/.devcontainer/devcontainer.json"):
            with self.subTest(name=name):
                self.assertEqual(self.run_script(self.write(name, '{"a": [1,], // b\n}\n'))[0], 0)
        self.write("linhas.jsonl", '{"a": 1} // comentário\n')
        self.assert_problem("linhas.jsonl:1: JSON inválido")

    def test_other_json_is_strict(self):
        for name in ("package.json", "app/data.json", "tsconfig/a.json", "vscode/settings.json"):
            for content in ('{"a": 1 // b\n}\n', '{"a": [1,]}\n'):
                with self.subTest(name=name, content=content):
                    self.assert_problem(f"{name}:1: JSON inválido", self.write(name, content))

    def test_comma_without_a_value_is_refused(self):
        for content in ("[,]\n", "{,}\n", "[1,,]\n", "[ /* nada */ , ]\n", '{"a":,}\n'):
            with self.subTest(content=content):
                self.assert_problem("tsconfig.json:1: JSON inválido", self.write("tsconfig.json", content))

    def test_json_broken_besides_the_comments(self):
        cases = {
            4: '{\n  /* um\n  dois */\n  "a" 1,\n}\n',
            2: '{"a": 1 // comentário\n"b": 2}\n',
            1: '{"a": "x // sem fim\n}\n',
        }
        for line, content in cases.items():
            with self.subTest(content=content):
                self.assert_problem(f"tsconfig.json:{line}: JSON inválido", self.write("tsconfig.json", content))
        self.assert_problem("tsconfig.json:1: JSON inválido", self.write("tsconfig.json", '{"a": 1,,}\n'))

    def test_clean_repo_ok(self):
        self.write(".gitignore", ".env\n")
        self.git("add", "-A")
        self.write("com espaço e ação.txt", "a\n")
        self.write(".env", "ignorado pelo git\n")
        (self.repo / ".harness/progress.md").unlink()
        self.assertEqual(self.run_script(), (0, ["lint: ok (8 arquivos)"]))
        self.assertEqual(self.run_copied_script(), (0, ["lint: ok (12 arquivos)"]))
        self.assertEqual(self.run_copied_script("nao-existe.py")[0], 1)


class FrontmatterTest(unittest.TestCase):
    def test_values(self):
        metadata, body = parse_frontmatter(
            '---\nname: a\ndescription: "x: y # \\"z\\""\nother: \'d\'\'agua\'\nmaxTurns: 60\n'
            "background: false\ntools: Read, Bash(git status)\npaths:\n  - .claude/**\n  - \"*.md\"\n---\ncorpo\n---\n"
        )
        self.assertEqual(metadata, {
            "name": "a", "description": 'x: y # "z"', "other": "d'agua", "maxTurns": 60, "background": False,
            "tools": "Read, Bash(git status)", "paths": [".claude/**", "*.md"],
        })
        self.assertEqual(body, "corpo\n---\n")

    def test_unquoted_colon_rejected(self):
        for value in ("faz isto: aquilo", "a # b", "[a]", "{a}", "*a", "&a", "!a", "|", ">", "%a", "@a", "`a`"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "linha 3"):
                parse_frontmatter(f"---\nname: a\ndescription: {value}\n---\n")

    def test_unclosed_frontmatter(self):
        for text in ("", "corpo\n", "---\nname: a\n", "---\nname: a\nname: b\n---\n", '---\nname: "a\n---\n'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_frontmatter(text)


class TypecheckTest(RepoTest):
    module = typecheck

    def settings(self, **changes):
        handler = {
            "type": "command", "command": 'python3 "$CLAUDE_PROJECT_DIR"/.claude/hooks/a.py',
            "timeout": 30, "onFailure": "block",
        }
        data = {
            "$schema": "https://json.schemastore.org/claude-code-settings.json",
            "permissions": {"deny": ["Read(.env)"], "ask": ["Bash(git tag v*)"]},
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{**handler, **changes.pop("handler", {})}]}]},
        }
        return self.write(".claude/settings.json", json.dumps({**data, **changes}))

    def test_missing_optional_files_skipped(self):
        code, lines = self.run_script()
        self.assertEqual(code, 0)
        self.assertIn("ausente: .claude/settings.json", lines)
        self.assertIn("ausente: .mcp.json", lines)
        self.assertEqual(lines[-1], "formatos: ok (7 arquivos)")
        self.assertEqual(self.run_copied_script(), (code, lines))

    def test_missing_mandatory_file_is_a_problem(self):
        for name, content in RECORDS.items():
            with self.subTest(name=name):
                (self.repo / name).unlink()
                self.assert_problem(f"{name}: arquivo obrigatório ausente")
                self.assertEqual(self.run_script()[1][-1], "formatos: 1 problema(s)")
                self.write(name, content)

    def test_graph_agent_without_file(self):
        self.write(".harness/graph.json", GRAPH_TEXT.replace("agent:builder", "agent:naoexiste"))
        self.assert_problem(
            ".harness/graph.json: implement: o agente de agent:naoexiste não existe: .claude/agents/naoexiste.md"
        )

    def test_duplicate_key_in_any_json(self):
        for name in (".harness/graph.json", ".harness/features.json", ".mcp.json"):
            with self.subTest(name=name):
                path = self.write(name, '{"version": 1, "x": {"dupla": 1, "dupla": 1}}\n')
                self.assert_problem(f"{name}: chave repetida no JSON: dupla", path)

    def test_settings_second_deny_rejected(self):
        text = '{"permissions": {"deny": ["Read(.env)"], "ask": ["Bash(git tag v*)"], "deny": []}}\n'
        path = self.write(".claude/settings.json", text)
        self.assert_problem(".claude/settings.json: chave repetida no JSON: deny", path)

    def test_file_without_rule_is_accepted(self):
        path = self.write("dados.json", "{")
        self.assertEqual(self.run_script(path), (0, ["formatos: ok (0 arquivos)"]))

    def test_broken_json_has_line(self):
        self.write(".harness/features.json", '{\n"version": 1,\n"features" []\n}\n')
        self.assert_problem(".harness/features.json: linha 3: JSON inválido")

    def test_features_schema(self):
        good = {"id": "F001", "title": "t", "acceptance": ["a"], "check": "true", "passes": False}
        cases = {
            "id repetido: F001": [good, good],
            "item 1: id fora da forma": [{**good, "id": "X1"}],
            "item 1: tipo errado em passes": [{**good, "passes": 1}],
            "F001: title e check": [{**good, "check": " "}],
            "F001: acceptance": [{**good, "acceptance": []}],
            "item 1: as chaves": [{"id": "F001"}],
        }
        for expected, features in cases.items():
            with self.subTest(expected):
                self.write(".harness/features.json", json.dumps({"version": 1, "features": features}))
                self.assert_problem(f".harness/features.json: {expected}")

    def test_progress_sections_and_size(self):
        sections = "# Passagem de bastão\n## Agora\n## Próximo\n## Histórico\n"
        self.write(".harness/progress.md", sections + "- a\n" * 196)
        self.assertEqual(self.run_script()[0], 0)
        self.write(".harness/progress.md", sections + "- a\n" * 197)
        self.assert_problem(".harness/progress.md: tem 201 linhas")
        self.write(".harness/progress.md", sections.replace("## Próximo\n", "") + "## Próximo\n")
        self.assert_problem(".harness/progress.md: as seções precisam ser")

    def test_bad_ledger_line_has_number(self):
        self.write(".harness/failure-log.jsonl", "{}\n")
        self.assert_problem(".harness/failure-log.jsonl: linha 1: ")

    def test_ledger_line_whose_node_left_the_graph(self):
        entry = {"ts": "2026-01-01T00:00:00Z", "session": "manual", "node": "etapa_antiga", "layer": "loop",
                 "signature": "abc", "summary": "a", "action": "b"}
        self.write(".harness/failure-log.jsonl", json.dumps(entry) + "\n")
        self.assertEqual(self.run_script()[0], 0)

    def test_agent_unknown_field(self):
        text = "---\nname: {}\ndescription: Faz algo\nmaxTurns: 3\n{}---\ncorpo\n"
        self.write(".claude/agents/a.md", text.format("a", ""))
        self.assertEqual(self.run_script()[0], 0)
        self.write(".claude/agents/a.md", text.format("a", "max_turns: 3\n"))
        self.assert_problem(".claude/agents/a.md: campo não aceito: max_turns")
        self.write(".claude/agents/a.md", text.format("b", ""))
        self.assert_problem(".claude/agents/a.md: name precisa ser igual ao nome do arquivo: a")

    def test_map_fields_are_accepted(self):
        hooks = ('hooks:\n  PreToolUse:\n    - matcher: "Bash"\n      hooks:\n        - type: command\n'
                 '          command: "./a.sh"\n')
        self.write(".claude/agents/a.md",
                   f"---\nname: a\n{hooks}experimental:\n  cacheTtl: 1h\nmcpServers:\n  - x:\n      type: http\n"
                   "description: x\n---\n")
        self.write(".claude/skills/s/SKILL.md", f"---\nname: s\n{hooks}metadata: {{a: b}}\ndescription: x\n---\n")
        self.write(".claude/commands/c.md", f"---\n{hooks}metadata:\n  a: b\ndescription: x\n---\n")
        self.assertEqual(self.run_script()[0], 0)
        self.write(".claude/agents/a.md", f"---\nname: a\n{hooks}description: x\nhook: y\n---\n")
        self.assert_problem(".claude/agents/a.md: campo não aceito: hook")

    def test_agent_official_fields(self):
        text = "---\nname: a\ndescription: x\n{}---\n"
        fields = "autoCompactWindow: 100000\ninitialPrompt: Comece\nmcpServers:\n  - context7\n"
        self.write(".claude/agents/a.md", text.format(fields))
        self.assertEqual(self.run_script()[0], 0)
        for scope in ("user", "project", "local"):
            with self.subTest(scope=scope):
                self.write(".claude/agents/a.md", text.format(f"memory: {scope}\n"))
                self.assertEqual(self.run_script()[0], 0)
        for scope in ("global", "Project", "true", ""):
            with self.subTest(scope=scope):
                self.write(".claude/agents/a.md", text.format(f"memory: {scope}\n"))
                self.assert_problem(".claude/agents/a.md: memory precisa ser user, project ou local")

    def test_skill_and_command_official_fields(self):
        fields = "background: false\nshell: bash\nlicense: MIT\ncompatibility: Python 3\n"
        skill = self.write(".claude/skills/s/SKILL.md",
                           f"---\nname: s\ndescription: x\n{fields}paths:\n  - .harness/**\n---\n")
        command = self.write(".claude/commands/c.md", f"---\ndescription: x\n{fields}---\n")
        self.assertEqual(self.run_script(skill, command), (0, ["formatos: ok (2 arquivos)"]))
        self.write(".claude/commands/c.md", "---\ndescription: x\npaths: src/a.py\n---\n")
        self.assert_problem(".claude/commands/c.md: campo não aceito: paths", command)

    def test_skill_description_and_when_to_use_share_the_limit(self):
        def skill(description, when):
            text = f"---\nname: s\ndescription: {'a' * description}\nwhen_to_use: {'b' * when}\n---\n"
            return self.write(".claude/skills/s/SKILL.md", text)

        self.assertEqual(self.run_script(skill(1000, 536))[0], 0)
        self.assert_problem(".claude/skills/s/SKILL.md: description passa de", skill(1000, 537))
        self.assert_problem(".claude/skills/s/SKILL.md: description passa de", skill(1, 1536))

    def test_skill_command_and_rule(self):
        self.write(".claude/skills/s/SKILL.md", '---\nname: s\ndescription: "a: b"\n---\n')
        self.write(".claude/commands/c.md", "---\ndescription: x\nallowed-tools: Bash(true)\n---\n")
        self.write(".claude/rules/r.md", "# Sem cabeçalho\n")
        self.write(".claude/rules/p.md", "---\npaths:\n  - .harness/**\n---\n")
        self.assertEqual(self.run_script()[0], 0)
        cases = (
            (".claude/skills/s/SKILL.md", "---\nname: t\ndescription: x\n---\n", "name precisa ser igual"),
            (".claude/skills/s/SKILL.md", "---\nname: s\ndescription: a <b>\n---\n", "description não pode ter"),
            (".claude/skills/s/SKILL.md", f"---\nname: s\ndescription: {'a' * 1537}\n---\n", "description passa de"),
            (".claude/commands/c.md", "---\nname: c\ndescription: x\n---\n", "campo não aceito: name"),
            (".claude/commands/c.md", "---\nmodel: x\n---\n", "falta description"),
            (".claude/rules/p.md", "---\nglobs: x\n---\n", "campo não aceito: globs"),
        )
        for name, text, expected in cases:
            with self.subTest(expected):
                self.assert_problem(f"{name}: {expected}", self.write(name, text))

    def test_settings_official_keys_are_accepted(self):
        self.write(".claude/hooks/a.py", "")
        path = self.settings(
            env={"A": "b"}, sandbox={"enabled": False},
            permissions={"allow": ["Bash(ls)"], "defaultMode": "acceptEdits", "additionalDirectories": ["../a"]},
        )
        self.assertEqual(self.run_script(path), (0, ["formatos: ok (1 arquivos)"]))

    def test_settings_handler_types(self):
        self.write(".claude/hooks/a.py", "")
        for handler, missing in (
            ({"type": "command", "command": "true"}, "command"), ({"type": "http", "url": "https://x"}, "url"),
            ({"type": "mcp_tool", "server": "s", "tool": "t"}, "tool"), ({"type": "prompt", "prompt": "p"}, "prompt"),
            ({"type": "agent", "prompt": "p"}, "prompt"),
        ):
            with self.subTest(handler["type"]):
                hooks = {"PreToolUse": [{"hooks": [handler]}]}
                self.assertEqual(self.run_script(self.settings(hooks=hooks))[0], 0)
                del handler[missing]
                self.assert_problem(f".claude/settings.json: hooks.PreToolUse: falta {missing}", self.settings(hooks=hooks))
        hooks = {"Stop": [{"hooks": [{"type": "command", "command": "python3", "args": [".claude/hooks/b.py"]}]}]}
        self.assert_problem(".claude/settings.json: hooks.Stop: o script .claude/hooks/b.py", self.settings(hooks=hooks))

    def test_settings_bad_rules_and_handlers(self):
        self.write(".claude/hooks/a.py", "")
        cases = (
            ({"permissions": {"deny": ["Write(.env)"]}}, "permissions.deny: use Edit(...)"),
            ({"permissions": {"deny": ["Read(a)", "Read(a)"]}}, "permissions.deny: regra repetida: Read(a)"),
            ({"permissions": {"allow": "Bash(ls)"}}, "permissions.allow precisa ser uma lista"),
            ({"handler": {"type": "script"}}, "hooks.PreToolUse: type"),
            ({"handler": {"timeout": True}}, "hooks.PreToolUse: timeout"),
            ({"handler": {"onFailure": "ignore"}}, "hooks.PreToolUse: onFailure"),
            ({"handler": {"args": "a.py"}}, "hooks.PreToolUse: args"),
            ({"handler": {"command": ""}}, "hooks.PreToolUse: falta command"),
            ({"hooks": {"Stop": {}}}, "hooks.Stop: precisa ser uma lista"),
            ({"hooks": {"Stopp": []}}, "hooks.Stopp: evento desconhecido"),
        )
        for changes, expected in cases:
            with self.subTest(expected):
                self.assert_problem(f".claude/settings.json: {expected}", self.settings(**changes))

    def test_settings_without_protection(self):
        for content in ("{}", '{"$schema": "x"}', '{"permissions": {}, "hooks": {}}'):
            with self.subTest(content=content):
                path = self.write(".claude/settings.json", content)
                self.assert_problem(".claude/settings.json: precisa ter permissions ou hooks", path)
        path = self.write(".claude/settings.json", '{"permissions": {"deny": ["Read(.env)"]}}')
        self.assertEqual(self.run_script(path)[0], 0)

    def test_settings_missing_script(self):
        self.assert_problem(
            ".claude/settings.json: hooks.PreToolUse: o script .claude/hooks/a.py não existe", self.settings()
        )

    def test_mcp_literal_header_rejected(self):
        def mcp(**server):
            return self.write(".mcp.json", json.dumps({"mcpServers": {"x": {"type": "http", **server}}}))

        good = {"url": "https://example.invalid/mcp"}
        for value in ("${TOKEN}", "Bearer ${TOKEN}"):
            self.assertEqual(self.run_script(mcp(**good, headers={"Authorization": value}))[0], 0)
        for value in ("valor-literal", "Bearer valor-literal", "${TOKEN:-valor-literal}"):
            with self.subTest(value=value):
                path = mcp(**good, headers={"Authorization": value})
                self.assert_problem(".mcp.json: x: o cabeçalho Authorization", path)
                self.assertNotIn("valor-literal", "\n".join(self.run_script(path)[1]))
        self.assert_problem(".mcp.json: x: a url precisa começar com https://", mcp(url="http://example.invalid"))


if __name__ == "__main__":
    unittest.main()
