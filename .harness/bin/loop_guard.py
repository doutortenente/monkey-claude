#!/usr/bin/env python3
"""Limites do laço de correção: tentativas, erro repetido, vaivém entre dois erros e tempo.

  record --run ID --result pass|fail   registra uma verificação (a saída dela vem pela entrada padrão)
  edge NODE --run ID                   gasta uma volta do nó para o alvo do seu onFail
  reset --run ID [--edges]             zera as tentativas (e as voltas, com --edges)
  show --run ID                        mostra o estado

Os limites vêm de `.harness/graph.json`: o primeiro nó do tipo loop e o onFail de cada nó.
"""
import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import re

from snapshot import HarnessError, now, read_state, repo_root, state_dir, write_state

RUN_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")

# Applied in this order after ANSI codes and the root path are gone.
NORMALIZERS = [(re.compile(pattern), replacement) for pattern, replacement in (
    # Folders under /tmp and random temp names go; the name of the file stays.
    (r"(?<![\w.])/tmp/(?:[^\s'\":,;()\[\]/]+/)*(?:tmp(?:[a-z0-9_]{8}|\.\w{10})(?![\w.-]))?", "<tmp>/"),
    (r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?", "<time>"),
    (r"\b\d{8}T\d{6}Z?\b", "<time>"),
    (r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b", "<time>"),
    (r"(?<![\w.])\d+(?:[.,]\d+)?\s?(?:ms|s)\b", "<dur>"),
    (r"\b0[xX][0-9a-fA-F]+\b", "<hex>"),
    (r"(?<![0-9A-Za-z])(?=\d*[a-fA-F])[0-9a-fA-F]{7,}(?![0-9A-Za-z])", "<hex>"),
    (r"\b([Ll]ine|[Ll]inha) \d+", r"\1 <n>"),
    (r":\d+(?=:)", ":<n>"),
    (r"\bRan \d+ tests?\b", "Ran <n> tests"),
    (r"\s+", " "),
)]
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\^_])")


def signature(text, root):
    """Same error, same signature, whatever the line numbers, times and temp folders."""
    text = ANSI_RE.sub("", text)
    text = re.sub(re.escape(str(root)) + r"(?![\w-])", "<root>", text)
    for pattern, replacement in NORMALIZERS:
        text = pattern.sub(replacement, text)
    return hashlib.sha256(text.strip().encode("utf-8", "replace")).hexdigest()[:16]


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def valid_state(data):
    signatures, edges = data.get("signatures"), data.get("edges")
    return (is_count(data.get("attempts"))
            and (data.get("startedAt") is None or is_count(data["startedAt"]))
            and isinstance(signatures, list) and all(isinstance(s, str) for s in signatures)
            and isinstance(edges, dict) and all(is_count(n) for n in edges.values()))


def state_path(root, run):
    return state_dir(root) / f"loop-{run}.json"


def load_state(root, run):
    return read_state(state_path(root, run), valid_state) or {
        "version": 1, "run": run, "startedAt": None, "attempts": 0, "signatures": [], "edges": {}}


def clear_attempts(state):
    state.update(startedAt=None, attempts=0, signatures=[])


def load_nodes(root):
    try:
        nodes = json.loads((root / ".harness/graph.json").read_text(encoding="utf-8"))["nodes"]
        return {node["id"]: node for node in nodes}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise HarnessError(f"não consegui ler .harness/graph.json: {error!r}") from error


def positive(holder, key):
    value = holder.get(key) if isinstance(holder, dict) else None
    if not is_count(value) or value == 0:
        raise HarnessError(f"limite ausente ou inválido em .harness/graph.json: {key}")
    return value


def halt_cause(state, node, instant):
    """Why the loop must stop, or None."""
    signatures = state["signatures"]
    same, window = positive(node, "sameErrorLimit"), positive(node, "oscillationWindow")
    last = signatures[-same:]
    if len(last) == same and len(set(last)) == 1:
        return "same_error"
    last = signatures[-window:]
    if len(last) == window and len(set(last)) == 2 and all(a != b for a, b in zip(last, last[1:])):
        return "oscillation"
    if state["attempts"] >= positive(node, "maxAttempts"):
        return "max_attempts"
    if instant - state["startedAt"] > positive(node.get("spendCap"), "maxMinutes") * 60:
        return "spend_minutes"
    return None


def record(root, run, result, text):
    node = next((n for n in load_nodes(root).values() if n.get("type") == "loop"), None)
    if node is None:
        raise HarnessError("o grafo não tem nó do tipo loop")
    state = load_state(root, run)
    decision, cause, mark = "pass", None, signature(text, root)
    if result == "pass":
        clear_attempts(state)
    else:
        instant = int(now().timestamp())
        if state["startedAt"] is None:
            state["startedAt"] = instant
        state["attempts"] += 1
        state["signatures"].append(mark)
        cause = halt_cause(state, node, instant)
        decision = "halt" if cause else "retry"
    answer = {"decision": decision, "cause": cause, "attempt": state["attempts"],
              "maxAttempts": positive(node, "maxAttempts"), "signature": mark}
    write_state(state_path(root, run), state, valid_state)
    return answer


def edge(root, run, name):
    """(answer, exit code) for one return trip from the node to its onFail target."""
    node = load_nodes(root).get(name)
    if node is None:
        raise HarnessError(f"nó desconhecido no grafo: {name}")
    on_fail = node.get("onFail")
    if not isinstance(on_fail, dict) or not isinstance(on_fail.get("target"), str):
        raise HarnessError(f"o nó {name} não tem volta (onFail) no grafo")
    limit = positive(on_fail, "maxRetries")
    state = load_state(root, run)
    count = state["edges"].get(name, 0)
    allowed = count < limit
    if allowed:
        count += 1
        state["edges"][name] = count
        write_state(state_path(root, run), state, valid_state)
    return {"decision": "go" if allowed else "stop", "node": name, "target": on_fail["target"],
            "count": count, "maxRetries": limit}, 0 if allowed else 3


def reset(root, run, edges):
    state = load_state(root, run)
    clear_attempts(state)
    if edges:
        state["edges"] = {}
    write_state(state_path(root, run), state, valid_state)
    return {"reset": True}


def run_id(text):
    if not RUN_RE.fullmatch(text):
        raise argparse.ArgumentTypeError("use de 1 a 80 letras, números, _ ou -")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Limites do laço de correção.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("record", "registra uma verificação"), ("edge", "gasta uma volta do nó"),
                       ("reset", "zera as tentativas"), ("show", "mostra o estado")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--run", required=True, type=run_id, metavar="ID", help="nome da execução")
        if name == "record":
            command.add_argument("--result", required=True, choices=("pass", "fail"))
        elif name == "edge":
            command.add_argument("node", help="nó do grafo")
        elif name == "reset":
            command.add_argument("--edges", action="store_true", help="zera também as voltas")
    args = parser.parse_args(argv)

    code = 0
    try:
        root = repo_root()
        if args.command == "record":
            text = "" if sys.stdin.isatty() else sys.stdin.buffer.read().decode("utf-8", "replace")
            answer = record(root, args.run, args.result, text)
        elif args.command == "edge":
            answer, code = edge(root, args.run, args.node)
        elif args.command == "reset":
            answer = reset(root, args.run, args.edges)
        else:
            answer = load_state(root, args.run)
    except (HarnessError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(answer, separators=(",", ":")))
    return code


if __name__ == "__main__":
    sys.exit(main())
