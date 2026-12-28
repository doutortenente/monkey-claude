#!/usr/bin/env python3
"""Confere e desenha o grafo de entrega (.harness/graph.json).

Uso: python3 .harness/bin/graph.py <validate|waves|mermaid> [--file CAMINHO]
"""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import re
from pathlib import Path

NODE_TYPES = ("task", "loop", "evaluator", "gate")
NODE_KEYS = {
    "id", "type", "dependsOn", "executor", "command", "maxAttempts", "sameErrorLimit",
    "oscillationWindow", "spendCap", "onFail", "freshContext", "readOnly", "approval",
}
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
EXECUTOR_PATTERN = re.compile(r"main|agent:[a-z0-9-]+")


def repo_root() -> Path:
    root = Path(__file__).resolve().parents[2]
    if (root / ".harness").is_dir():
        return root
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return Path(os.environ["CLAUDE_PROJECT_DIR"]).resolve()
    raise RuntimeError("não achei a raiz do repositório")


def unique_keys(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"chave repetida no JSON: {key}")
        result[key] = value
    return result


def load(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_positive_int(value) -> bool:
    return type(value) is int and value >= 1


def dependencies(node: dict) -> list:
    depends = node.get("dependsOn")
    return depends if isinstance(depends, list) else []


def find_cycle(nodes: dict) -> list:
    """Nós que sobram na ordem topológica, sem os que apenas dependem do ciclo."""
    left = {i: {d for d in dependencies(n) if isinstance(d, str) and d in nodes} for i, n in nodes.items()}
    while True:
        needed = set().union(*left.values()) if left else set()
        removable = [i for i in left if not (left[i] & left.keys()) or i not in needed]
        if not removable:
            return list(left)
        for i in removable:
            del left[i]


def ancestors(nodes: dict, start: str) -> set:
    seen, queue = set(), [start]
    while queue:
        for dep in dependencies(nodes[queue.pop()]):
            if isinstance(dep, str) and dep in nodes and dep not in seen:
                seen.add(dep)
                queue.append(dep)
    return seen


def check_on_fail(node: dict, nodes: dict) -> list:
    name, edge = node["id"], node["onFail"]
    if not isinstance(edge, dict):
        return [f"{name}: onFail precisa ser um objeto"]
    errors = []
    target = edge.get("target")
    if not isinstance(target, str) or target not in nodes:
        errors.append(f"{name}: onFail.target desconhecido: {target}")
    elif target not in ancestors(nodes, name):
        errors.append(f"{name}: onFail.target {target} não vem antes deste nó")
    if not is_positive_int(edge.get("maxRetries")):
        errors.append(f"{name}: onFail.maxRetries precisa ser um inteiro a partir de 1")
    return errors


def check_loop(node: dict) -> list:
    name, errors = node["id"], []
    if not is_text(node.get("command")):
        errors.append(f"{name}: laço sem command")
    for key in ("maxAttempts", "sameErrorLimit", "oscillationWindow"):
        if not is_positive_int(node.get(key)):
            errors.append(f"{name}: {key} precisa ser um inteiro a partir de 1")
    cap = node.get("spendCap")
    for key in ("maxMinutes", "maxVerifySeconds"):
        if not isinstance(cap, dict) or not is_positive_int(cap.get(key)):
            errors.append(f"{name}: spendCap.{key} precisa ser um inteiro a partir de 1")
    return errors


def check_evaluator(node: dict, nodes: dict) -> list:
    name, errors = node["id"], []
    for key in ("freshContext", "readOnly"):
        if node.get(key) is not True:
            errors.append(f"{name}: avaliador precisa de {key}: true")
    executor = node.get("executor")
    if not is_text(executor):
        return errors + [f"{name}: avaliador precisa de executor"]
    for other in sorted(ancestors(nodes, name)):
        if nodes[other].get("type") in ("task", "loop") and nodes[other].get("executor") == executor:
            errors.append(f"{name}: avaliador com o mesmo executor de {other}, que ele avalia")
    return errors


def validate(graph) -> tuple:
    """Devolve (erros, avisos)."""
    if not isinstance(graph, dict):
        return ["o grafo precisa ser um objeto JSON"], []
    errors, warnings = [], []
    if type(graph.get("version")) is not int or graph["version"] != 1:
        errors.append("version precisa ser 1")
    state_files = graph.get("stateFiles")
    if not isinstance(state_files, list) or not state_files or not all(map(is_text, state_files)):
        errors.append("stateFiles precisa ser uma lista de textos com pelo menos um item")
    raw_nodes = graph.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        return errors + ["nodes precisa ser uma lista com pelo menos um nó"], warnings

    nodes = {}
    for position, node in enumerate(raw_nodes, 1):
        if not isinstance(node, dict):
            errors.append(f"nó {position}: precisa ser um objeto")
            continue
        name = node.get("id")
        if not isinstance(name, str) or not ID_PATTERN.fullmatch(name):
            errors.append(f"nó {position}: id ausente ou inválido: {name}")
        elif name in nodes:
            errors.append(f"id repetido: {name}")
        else:
            nodes[name] = node

    evaluators = {i for i, n in nodes.items() if n.get("type") == "evaluator"}
    gates = [i for i, n in nodes.items() if n.get("type") == "gate"]
    for name, node in nodes.items():
        kind = node.get("type")
        if kind not in NODE_TYPES:
            errors.append(f"{name}: type inválido: {kind}")
        if not isinstance(node.get("dependsOn"), list):
            errors.append(f"{name}: dependsOn precisa ser uma lista")
        for dep in dependencies(node):
            if not isinstance(dep, str) or dep not in nodes:
                errors.append(f"{name}: dependsOn desconhecido: {dep}")
        executor = node.get("executor", "main")
        if not isinstance(executor, str) or not EXECUTOR_PATTERN.fullmatch(executor):
            errors.append(f"{name}: executor precisa ser main ou agent:<nome>, em minúsculas: {executor!r}")
        if "onFail" in node:
            errors.extend(check_on_fail(node, nodes))
        if kind == "loop":
            errors.extend(check_loop(node))
        if kind == "evaluator":
            errors.extend(check_evaluator(node, nodes))
        if kind == "gate":
            if node.get("approval") != "human":
                errors.append(f'{name}: portão precisa de approval: "human"')
            if not evaluators & ancestors(nodes, name):
                errors.append(f"{name}: portão sem avaliador antes dele")
        warnings.extend(f"{name}: chave desconhecida: {key}" for key in node if key not in NODE_KEYS)

    cycle = find_cycle(nodes)
    if cycle:
        errors.append("ciclo entre os nós: " + ", ".join(cycle))
    if not evaluators:
        errors.append("falta um nó evaluator")
    if not gates:
        errors.append("falta um nó gate")
    return errors, warnings


def waves(graph: dict) -> list:
    """Ondas de um grafo válido: cada onda só depende das anteriores."""
    pending = {n["id"]: set(n["dependsOn"]) for n in graph["nodes"]}
    result = []
    while pending:
        wave = [name for name, deps in pending.items() if not deps & pending.keys()]
        if not wave:
            raise ValueError("o grafo tem ciclo")
        result.append(wave)
        for name in wave:
            del pending[name]
    return result


def wave_lines(graph: dict) -> list:
    return [f"Wave {n}: {', '.join(wave)}" for n, wave in enumerate(waves(graph), 1)]


def mermaid_lines(graph: dict) -> list:
    lines = ["flowchart LR"]
    for node in graph["nodes"]:
        lines.extend(f"  {dep} --> {node['id']}" for dep in node["dependsOn"])
    for node in graph["nodes"]:
        edge = node.get("onFail")
        if edge:
            lines.append(f"  {node['id']} -. \"onFail, max {edge['maxRetries']}\" .-> {edge['target']}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description="Confere e desenha o grafo de entrega.")
    parser.add_argument("command", choices=("validate", "waves", "mermaid"))
    parser.add_argument("--file", help="outro arquivo de grafo (padrão: .harness/graph.json)")
    args = parser.parse_args()

    try:
        graph = load(args.file or repo_root() / ".harness" / "graph.json")
        errors, warnings = validate(graph)
    except (OSError, ValueError) as error:
        errors, warnings = [f"não consegui ler o grafo: {error}"], []

    if errors or args.command == "validate":
        print("INVALID" if errors else "VALID")
        for text in errors:
            print(f"erro: {text}")
        for text in warnings:
            print(f"aviso: {text}")
    if errors:
        return 1
    print("\n".join(mermaid_lines(graph) if args.command == "mermaid" else wave_lines(graph)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
