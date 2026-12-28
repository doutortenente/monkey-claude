#!/usr/bin/env python3
"""Diário de falhas por camada (.harness/failure-log.jsonl), uma linha JSON por falha.

Uso:
  python3 .harness/bin/failure_log.py add --node NÓ --layer CAMADA --summary TEXTO --action TEXTO
  python3 .harness/bin/failure_log.py validate
  python3 .harness/bin/failure_log.py tail [-n 3]
"""
import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import os
import re
import time
from pathlib import Path

import graph

LAYERS = ("prompt", "context", "harness", "loop", "graph")
KEYS = ("ts", "session", "node", "layer", "signature", "summary", "action")
MAX_TEXT = 500


def ledger_path() -> Path:
    override = os.environ.get("HARNESS_FAILURE_LOG")
    return Path(override) if override else graph.repo_root() / ".harness" / "failure-log.jsonl"


def node_ids() -> set:
    """Nós aceitos por `add`: os do grafo e `none`."""
    data = graph.load(graph.repo_root() / ".harness" / "graph.json")
    try:
        return {node["id"] for node in data["nodes"]} | {"none"}
    except (KeyError, TypeError) as error:
        raise ValueError("o grafo não tem uma lista de nós com id") from error


def read_ledger() -> str:
    path = ledger_path()
    return path.read_text(encoding="utf-8") if path.exists() else ""


def ledger_lines(text: str) -> list:
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def check_line(line: str):
    """Devolve a mensagem de erro da linha, ou None.

    O nó só precisa ter a forma de um id: o diário é histórico, e um nó pode sair do grafo depois.
    """
    try:
        entry = json.loads(line)
    except ValueError:
        return "não é JSON"
    if not isinstance(entry, dict) or set(entry) != set(KEYS):
        return "as chaves precisam ser exatamente " + ", ".join(KEYS)
    for key in KEYS:
        value = entry[key]
        if not isinstance(value, str) or not value or value != " ".join(value.split()):
            return f"{key} precisa ser um texto de uma linha, não vazio"
    try:
        time.strptime(entry["ts"], "%Y-%m-%dT%H:%M:%SZ")
        valid_time = re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", entry["ts"])
    except ValueError:
        valid_time = None
    if not valid_time:
        return "ts precisa ter a forma AAAA-MM-DDTHH:MM:SSZ"
    if entry["layer"] not in LAYERS:
        return f"camada desconhecida: {entry['layer']}"
    if not graph.ID_PATTERN.fullmatch(entry["node"]):
        return f"nó com id inválido: {entry['node']}"
    for key in ("summary", "action"):
        if len(entry[key]) > MAX_TEXT:
            return f"{key} passa de {MAX_TEXT} caracteres"
    return None


def check_text(text: str) -> list:
    """Devolve [(número da linha, mensagem)]."""
    checked = ((number, check_line(line)) for number, line in enumerate(ledger_lines(text), 1))
    return [(number, message) for number, message in checked if message]


def one_line(text: str) -> str:
    return " ".join(text.split())


def short_text(text: str) -> str:
    return one_line(text)[:MAX_TEXT].rstrip()


def append(line: str) -> None:
    path = ledger_path()
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        size = os.fstat(descriptor).st_size
        # Uma última linha cortada não pode se juntar à nova.
        prefix = "\n" if size and os.pread(descriptor, 1, size - 1) != b"\n" else ""
        os.write(descriptor, (prefix + line + "\n").encode("utf-8"))
    finally:
        os.close(descriptor)


def add(args, parser) -> int:
    summary, action = short_text(args.summary), short_text(args.action)
    if not summary or not action:
        parser.error("--summary e --action não podem ser vazios")
    nodes = node_ids()
    if args.node not in nodes:
        parser.error(f"nó desconhecido: {args.node} (use {', '.join(sorted(nodes))})")
    now = float(os.environ.get("HARNESS_NOW") or time.time())
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "session": one_line(args.session) or "manual",
        "node": args.node,
        "layer": args.layer,
        "signature": one_line(args.signature) or hashlib.sha256(summary.encode("utf-8")).hexdigest()[:16],
        "summary": summary,
        "action": action,
    }
    append(json.dumps(entry, ensure_ascii=False))
    print(f"registrado: {entry['ts']} {entry['layer']} {entry['node']}")
    return 0


def validate() -> int:
    text = read_ledger()
    problems = check_text(text)
    for number, message in problems:
        print(f"linha {number}: {message}")
    if problems:
        return 1
    print(f"diário: ok ({len(ledger_lines(text))} linhas)")
    return 0


NO_FAILURES = "sem falhas registradas"


def tail_lines(count: int) -> list:
    """Duas linhas por falha: o que aconteceu e o que foi feito."""
    result = []
    for line in ledger_lines(read_ledger())[-count:]:
        try:
            entry = json.loads(line)
            result += [f"{entry['ts']} [{entry['layer']}] {entry['node']}: {entry['summary']}",
                       f"  feito: {entry['action']}"]
        except (ValueError, KeyError, TypeError):
            result.append("(linha ilegível; rode failure_log.py validate)")
    return result or [NO_FAILURES]


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise ValueError
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Diário de falhas por camada.")
    commands = parser.add_subparsers(dest="command", required=True)
    add_parser = commands.add_parser("add", help="registra uma falha")
    add_parser.add_argument("--node", required=True, help="nó do grafo, ou none")
    add_parser.add_argument("--layer", required=True, choices=LAYERS)
    add_parser.add_argument("--summary", required=True)
    add_parser.add_argument("--action", required=True)
    add_parser.add_argument("--session", default="manual")
    add_parser.add_argument("--signature", default="")
    commands.add_parser("validate", help="confere todas as linhas")
    tail_parser = commands.add_parser("tail", help="mostra as últimas falhas")
    tail_parser.add_argument("-n", type=positive_int, default=3)
    args = parser.parse_args()

    try:
        if args.command == "add":
            return add(args, add_parser)
        if args.command == "validate":
            return validate()
        print("\n".join(tail_lines(args.n)))
        return 0
    except (OSError, ValueError) as error:
        print(f"erro: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
