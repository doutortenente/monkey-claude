#!/usr/bin/env python3
"""Resumo da situação do repositório, em até 30 linhas.

Uso: python3 .harness/bin/status.py [--check-features [--write]]
  --check-features  roda a checagem de cada recurso de .harness/features.json
  --write           grava o resultado em `passes`
"""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import shlex
import signal
import subprocess
import tempfile
from pathlib import Path

MAX_LINES = 30
MAX_WIDTH = 200
SECTION_LINES = 6
CHECK_SECONDS = 120


def repo_root() -> Path:
    root = Path(__file__).resolve().parents[2]
    if (root / ".harness").is_dir():
        return root
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return Path(os.environ["CLAUDE_PROJECT_DIR"]).resolve()
    raise RuntimeError("não achei a raiz do repositório")


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, errors="replace", timeout=5
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git saiu com {result.returncode}")
    return result.stdout


def branch_part(root: Path) -> list:
    branch = git(root, "branch", "--show-current").strip() or "(sem ramo)"
    changed = git(root, "status", "--porcelain", "--untracked-files=all").splitlines()
    return [f"ramo: {branch}, {len(changed)} arquivo(s) sem commit"]


def graph_part(root: Path) -> list:
    import graph
    data = graph.load(root / ".harness" / "graph.json")
    errors, _ = graph.validate(data)
    if errors:
        return [f"grafo: INVALID, {len(errors)} erro(s)"]
    return [f"grafo: VALID, {len(graph.waves(data))} ondas"]


def section_part(root: Path, title: str) -> list:
    lines = (root / ".harness" / "progress.md").read_text(encoding="utf-8").splitlines()
    if f"## {title}" not in lines:
        raise ValueError("seção ausente em .harness/progress.md")
    body = []
    for line in lines[lines.index(f"## {title}") + 1:]:
        if line.startswith("## "):
            break
        if line.strip():
            body.append(line)
    return [f"== {title} =="] + body[:SECTION_LINES]


def read_features(root: Path) -> dict:
    return json.loads((root / ".harness" / "features.json").read_text(encoding="utf-8"))


def features_part(root: Path) -> list:
    features = read_features(root)["features"]
    failing = [feature["id"] for feature in features if feature["passes"] is not True]
    line = f"recursos do harness conferidos: {len(features) - len(failing)} de {len(features)} passam"
    return [line + (f"; faltam {', '.join(failing)}" if failing else "")]


def is_readable_state(path: Path) -> bool:
    try:
        return isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError, RecursionError):
        return False


def state_part(root: Path) -> list:
    """Uma linha só, e só quando há arquivo de estado ilegível; o conteúdo dele nunca aparece."""
    folder = Path(os.environ.get("HARNESS_STATE_DIR") or root / ".harness" / ".state")
    bad = [path.name for path in sorted(folder.glob("*.json")) if not is_readable_state(path)]
    if len(bad) > 1:
        return [f"estado: {len(bad)} arquivos ilegíveis e ignorados; eles são refeitos sozinhos: {', '.join(bad)}"]
    return [f"estado: {name} ilegível e ignorado; ele é refeito sozinho" for name in bad]


def failures_part(root: Path) -> list:
    import failure_log
    lines = failure_log.tail_lines(3)
    if lines == [failure_log.NO_FAILURES]:
        return lines
    return ["== Últimas falhas (cada uma traz o que foi feito) =="] + lines


def summary(root: Path) -> list:
    parts = (
        ("ramo", branch_part),
        ("grafo", graph_part),
        ("Agora", lambda r: section_part(r, "Agora")),
        ("Próximo", lambda r: section_part(r, "Próximo")),
        ("recursos", features_part),
        ("estado", state_part),
        ("últimas falhas", failures_part),
    )
    lines = ["== monkey-claude: situação =="]
    for name, part in parts:
        try:
            lines.extend(part(root))
        except Exception as error:  # o resumo nunca pode derrubar o início da sessão
            detail = " ".join(str(error).split()) or type(error).__name__
            lines.append(f"{name}: não consegui ler ({detail})")
    return [line[:MAX_WIDTH] for line in lines[:MAX_LINES]]


def run_check(root: Path, command: str) -> bool:
    env = {key: value for key, value in os.environ.items() if key != "HARNESS_VERIFY_ACTIVE"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(
                shlex.split(command), cwd=root, env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
            )
        except (OSError, ValueError, IndexError):
            return False
        try:
            code = process.wait(timeout=CHECK_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return False
        output.seek(0)
        # Antes do Python 3.12, um arquivo de teste ausente também sai com 0.
        return code == 0 and b"\nRan 0 tests" not in output.read()


def write_features(root: Path, data: dict) -> None:
    target = root / ".harness" / "features.json"
    temporary = target.with_name(f"features.json.tmp-{os.getpid()}")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def check_features(root: Path, write: bool) -> int:
    try:
        data = read_features(root)
        checks = [(feature, feature["id"], feature["check"]) for feature in data["features"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"recursos: não consegui ler ({error})", file=sys.stderr)
        return 1
    for feature, name, command in checks:
        feature["passes"] = run_check(root, command)
        print(f"{name}: {'passa' if feature['passes'] else 'falha'}", flush=True)
    if write:
        write_features(root, data)
    return 0 if all(feature["passes"] for feature, _, _ in checks) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Resumo da situação do repositório.")
    parser.add_argument("--check-features", action="store_true", help="roda a checagem de cada recurso")
    parser.add_argument("--write", action="store_true", help="grava o resultado em features.json")
    args = parser.parse_args()
    if args.write and not args.check_features:
        parser.error("--write só vale junto com --check-features")
    sys.stdout.reconfigure(errors="backslashreplace")

    root = repo_root()
    if args.check_features:
        return check_features(root, args.write)
    print("\n".join(summary(root)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
