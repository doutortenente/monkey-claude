#!/usr/bin/env python3
"""Checagem do arquivo que acabou de ser editado (PostToolUse de Edit, Write e NotebookEdit).

Roda lint.py e typecheck.py só nesse arquivo. Um problema volta para o agente na hora;
a edição fica. Arquivo fora do repositório ou ignorado pelo git não é conferido.

Saída: sempre 0, com um JSON ou nada.
"""
import sys

sys.dont_write_bytecode = True

import json
import os
from pathlib import Path

CHECK_SECONDS = 20
SHOWN_LINES = 30


def edited_file(data, root):
    """Path relative to the root, or None when there is nothing to check."""
    given = data["tool_input"].get("file_path") or data["tool_input"].get("notebook_path")
    if not given:
        raise ValueError("a ferramenta não informou o arquivo")
    path = Path(data.get("cwd") or root, given)
    try:
        relative = (path.parent.resolve() / path.name).relative_to(root).as_posix()
    except ValueError:
        return None
    if not (root / relative).is_file() or relative.startswith((".harness/.state/", ".git/")):
        return None
    return relative


def handle(data):
    """The JSON object to print, or None."""
    import hooklib as lib
    root = lib.repo_root()
    name = edited_file(data, root)
    if name is None or lib.git(root, "check-ignore", "-q", "--", name)[0] == 0:
        return None
    problems = []
    for script in ("lint.py", "typecheck.py"):
        command = [sys.executable, str(root / ".harness/bin" / script), str(root / name)]
        code, text = lib.run_limited(command, root, CHECK_SECONDS)
        if code is None:
            raise RuntimeError(f"{script} passou de {CHECK_SECONDS} s")
        if code and "Traceback (most recent call last)" in text:
            raise RuntimeError(f"{script} quebrou: {text.splitlines()[-1]}")
        if code:
            problems += text.splitlines()
    if not problems:
        return None
    return {"decision": "block", "reason": f"{name} foi salvo, mas a checagem achou problema. Corrija agora, com a "
                                           "ferramenta de edição:\n" + "\n".join(problems[:SHOWN_LINES])}


def main():
    try:
        answer = handle(json.loads(sys.stdin.buffer.read()))
    except Exception as error:
        answer = {"systemMessage": f"Harness: a checagem do arquivo editado não aconteceu. Peça à sessão que faça "
                                   f"a verificação completa antes de entregar. Detalhe técnico: {error!r}"}
    if answer:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
