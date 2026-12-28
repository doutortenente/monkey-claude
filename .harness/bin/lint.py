#!/usr/bin/env python3
"""Lint sem dependências: Python, shell, JSON, higiene de texto e nomes de arquivo secreto.

Uso: python3 .harness/bin/lint.py [caminho...]   (sem caminho: todos os arquivos do git)
"""
import sys

sys.dont_write_bytecode = True

import argparse
import ast
import fnmatch
import json
import os
import re
import subprocess
import warnings
from pathlib import Path

SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*")
SCRIPT_DIRS = (".harness/bin", ".claude/hooks")
LOCAL_MODULE_DIRS = SCRIPT_DIRS + (".harness/tests",)
# Textos entre aspas vêm primeiro, para que "https://..." não pareça um comentário.
JSON_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
JSON_LAST_COMMA = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])')
JSON_WITH_COMMENTS = ("tsconfig*.json", "jsconfig*.json", "*.jsonc")
JSON_WITH_COMMENTS_DIRS = {".vscode", ".devcontainer"}
CONFLICT_MARKS = ("<" * 7 + " ", ">" * 7 + " ")


def repo_root() -> Path:
    root = Path(__file__).resolve().parents[2]
    if (root / ".harness").is_dir():
        return root
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return Path(os.environ["CLAUDE_PROJECT_DIR"]).resolve()
    raise RuntimeError("não achei a raiz do repositório")


def git_files(root: Path, *options: str) -> list:
    result = subprocess.run(["git", "ls-files", "-z", *options], cwd=root, capture_output=True, check=True)
    return sorted({os.fsdecode(name) for name in result.stdout.split(b"\0") if name})


def relative_name(root: Path, given: str) -> str:
    """Caminho relativo à raiz; fora dela, o caminho como veio."""
    parent = Path(given).parent.resolve()
    try:
        return (parent / Path(given).name).relative_to(root).as_posix()
    except ValueError:
        return given


def is_local_only(name: str) -> bool:
    return name.startswith(".harness/.state/") or "__pycache__" in Path(name).parts[:-1]


def is_secret_name(name: str) -> bool:
    path = Path(name)
    return "secrets" in path.parts[:-1] or any(fnmatch.fnmatch(path.name, p) for p in SECRET_NAMES)


def check_text(name: str, text: str) -> list:
    problems = []
    if text and not text.endswith("\n"):
        problems.append((text.count("\n") + 1, "falta a quebra de linha no fim do arquivo"))
    for number, line in enumerate(text.split("\n"), 1):
        if line.endswith("\r"):
            problems.append((number, "quebra de linha do Windows (CRLF)"))
            line = line.rstrip("\r")
        if line.startswith(CONFLICT_MARKS):
            problems.append((number, "marca de conflito do git"))
        if not name.endswith(".md") and line != line.rstrip(" \t"):
            problems.append((number, "espaço no fim da linha"))
        if name.endswith(".py") and re.match(r" *\t", line):
            problems.append((number, "tabulação no recuo"))
    return problems


def imported_modules(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.lineno, node.module.split(".")[0]


def turns_bytecode_off(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Attribute) and t.attr == "dont_write_bytecode" for t in node.targets)
        and isinstance(node.value, ast.Constant)
        and node.value.value is True
        for node in ast.walk(tree)
    )


def check_python(root: Path, name: str, text: str) -> list:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except SyntaxError as error:
        return [(error.lineno or 1, f"erro de sintaxe em Python: {error.msg}")]
    problems = []
    if name.startswith((".harness/", ".claude/hooks/")):
        folders = [root / folder for folder in LOCAL_MODULE_DIRS] + [(root / name).parent]
        local = {file.stem for folder in folders for file in folder.glob("*.py")}
        for number, module in imported_modules(tree):
            if module not in sys.stdlib_module_names and module not in local:
                problems.append((number, f"módulo de fora da biblioteca padrão: {module}"))
    if Path(name).parent.as_posix() in SCRIPT_DIRS and not turns_bytecode_off(tree):
        problems.append((1, "falta sys.dont_write_bytecode = True"))
    return problems


def check_shell(path: Path) -> list:
    result = subprocess.run(
        ["bash", "-n", str(path)], capture_output=True, text=True, errors="replace",
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode == 0:
        return []
    first = (result.stderr.strip() or "bash -n falhou").splitlines()[0]
    found = re.search(r": line (\d+): (.*)", first)
    number, message = (int(found[1]), found[2]) if found else (1, first)
    return [(number, f"erro de sintaxe em shell: {message}")]


def plain_json(text: str) -> str:
    """Tira comentários e a última vírgula, sem mudar o número das linhas."""
    def comment(found):
        return found[0] if found[0].startswith('"') else " " + "\n" * found[0].count("\n")

    def last_comma(found):
        # Sem um valor antes, como em [,], a vírgula fica e o erro aparece.
        before = found.string[:found.start()].rstrip()[-1:]
        return found[0] if found[0] != "," or before in ("", "[", "{", ",", ":") else " "

    return JSON_LAST_COMMA.sub(last_comma, JSON_COMMENT.sub(comment, text))


def json_error(text: str) -> list:
    try:
        json.loads(text)
    except json.JSONDecodeError as error:
        return [(error.lineno, f"JSON inválido: {error.msg}")]
    return []


def allows_comments(name: str) -> bool:
    path = Path(name)
    return bool(JSON_WITH_COMMENTS_DIRS & set(path.parts[:-1])) or any(
        fnmatch.fnmatchcase(path.name, pattern) for pattern in JSON_WITH_COMMENTS
    )


def check_json(name: str, text: str) -> list:
    return json_error(plain_json(text) if allows_comments(name) else text)


def check_json_lines(text: str) -> list:
    problems = []
    for number, line in enumerate(text.removesuffix("\n").split("\n") if text else [], 1):
        problems.extend((number, message) for _, message in json_error(line))
    return problems


def check_file(root: Path, name: str) -> list:
    path = root / name
    problems = []
    if is_secret_name(name):
        problems.append((1, "nome de arquivo secreto não entra no repositório"))
        return problems
    if path.is_symlink() or not path.is_file():
        return problems
    data = path.read_bytes()
    if b"\0" in data:
        return problems
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return [(data.count(b"\n", 0, error.start) + 1, "o texto não está em UTF-8")]
    problems.extend(check_text(name, text))
    if name.endswith(".py"):
        problems.extend(check_python(root, name, text))
    if name.endswith(".sh"):
        problems.extend(check_shell(path))
    if name.endswith((".json", ".jsonc")):
        problems.extend(check_json(name, text))
    if name.endswith(".jsonl"):
        problems.extend(check_json_lines(text))
    return sorted(problems)


def main() -> int:
    parser = argparse.ArgumentParser(description="Lint sem dependências.")
    parser.add_argument("paths", nargs="*", help="arquivos (padrão: todos os do git)")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")

    root = repo_root()
    count = 0
    if args.paths:
        names = [relative_name(root, path) for path in args.paths]
        for name in names:
            if not (root / name).is_file():
                print(f"{name}:1: arquivo não encontrado")
                count += 1
    else:
        # Um arquivo apagado e ainda não commitado continua na lista do git.
        listed = git_files(root, "-co", "--exclude-standard")
        names = [name for name in listed if os.path.lexists(root / name)]
        for name in filter(is_local_only, git_files(root)):
            print(f"{name}:1: estado ou cache local não entra no git; tire com git rm --cached")
            count += 1
    for name in names:
        for number, message in check_file(root, name):
            print(f"{name}:{number}: {message}")
            count += 1
    print(f"lint: {count} problema(s)" if count else f"lint: ok ({len(names)} arquivos)")
    return 1 if count else 0


if __name__ == "__main__":
    sys.exit(main())
