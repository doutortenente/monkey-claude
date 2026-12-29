#!/usr/bin/env python3
"""Avaliações (evals): tarefas tiradas de falhas reais do diário, com nota dada por código.

Uso:
  python3 .harness/bin/evals.py list
  python3 .harness/bin/evals.py validate
  python3 .harness/bin/evals.py run --max-budget-usd VALOR [--case ID] [--trials N] [--model M]
                                    [--without CAMINHO]...

`run` chama o Claude de verdade e custa dinheiro: só à mão, nunca na verificação nem nos testes.
O valor é um teto aproximado da execução inteira, dividido por igual entre as tentativas: o gasto pode
passar dele. Tentativa que estoura o tempo ou volta sem resposta legível entra na soma com custo 0.
`--without` tira um arquivo ou pasta da cópia: rodar com e sem uma peça mostra se ela ajuda.
Saída de `run`: 0 tudo passou, 1 alguma tentativa falhou, 2 não deu para rodar.
"""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

import failure_log
import graph

CASE_KEYS = {"id", "signature", "prompt", "checks"}
CHECK_KEYS = {"must_match", "must_not_match", "commands"}
CALL_SECONDS = 1200
COMMAND_SECONDS = 300
MAX_REASON = 200
# As respostas ficam fora da cópia, para o agente avaliado não as ler.
HIDDEN = ".harness/evals"
# Flags de https://code.claude.com/docs/en/cli-reference.
CLAUDE_FLAGS = (
    "--output-format", "json", "--no-session-persistence", "--setting-sources", "project",
    "--permission-mode", "acceptEdits",
    "--allowedTools", "Bash(python3 *)", "Bash(bash .harness/bin/verify.sh *)",
)
# Com uma peça a menos, a verificação completa falharia por isso e prenderia o agente no laço.
STOP_CHECK = "python3 .harness/bin/lint.py"


def cases_path() -> Path:
    return graph.repo_root() / ".harness" / "evals" / "cases.json"


def path_error(name):
    """Mensagem de erro de um caminho que sai da cópia, ou None."""
    if not graph.is_text(name):
        return "caminho vazio"
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] == ".git":
        return f"o caminho precisa ficar dentro da cópia: {name}"
    return None


def check_checks(checks) -> list:
    if not isinstance(checks, dict) or not checks or not set(checks) <= CHECK_KEYS:
        return ["checks precisa ter ao menos uma destas chaves, e só elas: " + ", ".join(sorted(CHECK_KEYS))]
    problems = []
    for key, items in checks.items():
        if not isinstance(items, list) or not items or not all(graph.is_text(item) for item in items):
            problems.append(f"{key} precisa ser uma lista de textos, não vazia")
            continue
        for pattern in items if key != "commands" else ():
            try:
                re.compile(pattern)
            except re.error as error:
                problems.append(f"{key}: expressão inválida ({error}): {pattern}")
    return problems


def check_case(case, signatures: set) -> list:
    if not isinstance(case, dict) or set(case) - {"setup"} != CASE_KEYS:
        return ["as chaves precisam ser " + ", ".join(sorted(CASE_KEYS)) + " e, se preciso, setup"]
    problems = [f"{key} precisa ser um texto não vazio" for key in ("id", "signature", "prompt")
                if not graph.is_text(case[key])]
    if problems:
        return problems
    if not graph.ID_PATTERN.fullmatch(case["id"]):
        problems.append("id só aceita letras sem acento, números, _ e -")
    if case["prompt"].startswith("-"):
        problems.append("prompt não pode começar com -, porque pareceria uma opção")
    if case["signature"] not in signatures:
        problems.append(f"a assinatura não existe no diário de falhas: {case['signature']}")
    setup = case.get("setup", {})
    if not isinstance(setup, dict) or not all(isinstance(text, str) for text in setup.values()):
        problems.append("setup precisa ser um objeto de caminho para texto")
    else:
        problems.extend(filter(None, map(path_error, setup)))
    return problems + check_checks(case["checks"])


def check_cases(data, signatures: set) -> list:
    if not isinstance(data, dict) or set(data) != {"version", "cases"} or data["version"] != 1:
        return ["precisa ser um objeto com version 1 e cases"]
    if not isinstance(data["cases"], list) or not data["cases"]:
        return ["cases precisa ser uma lista com pelo menos um caso"]
    problems, seen = [], set()
    for position, case in enumerate(data["cases"], 1):
        name = case.get("id") if isinstance(case, dict) else None
        label = name if graph.is_text(name) else f"caso {position}"
        problems.extend(f"{label}: {message}" for message in check_case(case, signatures))
        if graph.is_text(name) and name in seen:
            problems.append(f"{label}: id repetido")
        seen.add(label)
    return problems


def diary_signatures() -> set:
    text = failure_log.read_ledger()
    if failure_log.check_text(text):
        raise ValueError("o diário de falhas tem linha inválida; rode failure_log.py validate")
    return {json.loads(line)["signature"] for line in failure_log.ledger_lines(text)}


def load_cases() -> tuple:
    """(casos, problemas); com problemas, a lista de casos vem vazia."""
    data = graph.load(cases_path())
    problems = check_cases(data, diary_signatures())
    return ([], problems) if problems else (data["cases"], [])


def clean_env(**extra) -> dict:
    """O ambiente sem o que apontaria para o repositório de verdade."""
    env = {key: value for key, value in os.environ.items()
           if key != "CLAUDE_PROJECT_DIR" and not key.startswith("HARNESS_")
           and (not key.startswith("GIT_") or key.startswith("GIT_CONFIG"))}
    return {**env, "PYTHONDONTWRITEBYTECODE": "1", **extra}


def run_limited(command: list, folder: Path, env: dict, seconds: int) -> tuple:
    """(código de saída, stdout, stderr); o código é None quando o tempo acabou."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                   stdout=out, stderr=err, start_new_session=True)
        try:
            code = process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            # Nada do que a tentativa abriu continua rodando depois dela.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", "replace"))
        return code, *texts


def git(folder: Path, *args) -> str:
    done = subprocess.run(["git", "-C", str(folder), *map(str, args)], env=clean_env(),
                          capture_output=True, text=True, errors="replace")
    if done.returncode:
        raise RuntimeError(f"git {args[0]}: {done.stderr.strip() or done.returncode}")
    return done.stdout


def inside(clone: Path, name: str) -> Path:
    """O caminho dentro da cópia; um atalho (link) que leve para fora é recusado."""
    message = path_error(name)
    target = clone / name
    if message or not target.parent.resolve().is_relative_to(clone.resolve()):
        raise ValueError(message or f"o caminho precisa ficar dentro da cópia: {name}")
    return target


def remove(clone: Path, name: str) -> None:
    target = inside(clone, name)
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    elif os.path.lexists(target):
        target.unlink()
    else:
        raise ValueError(f"--without: não existe no último commit: {name}")


def make_clone(root: Path, clone: Path, without: list, setup: dict) -> None:
    """Cópia do último commit, sem histórico nem endereço de envio."""
    git(root, "clone", "--quiet", "--no-hardlinks", root, clone)
    for name in without:
        remove(clone, name)
    if (clone / HIDDEN).is_dir():
        remove(clone, HIDDEN)
    shutil.rmtree(clone / ".git")
    git(clone, "init", "--quiet", "--initial-branch=avaliacao")
    git(clone, "add", "--all")
    git(clone, "-c", "user.name=evals", "-c", "user.email=evals@example.invalid", "-c", "commit.gpgsign=false",
        "-c", f"core.hooksPath={os.devnull}", "commit", "--quiet", "--allow-empty", "-m", "ponto de partida")
    for name, text in setup.items():
        target = inside(clone, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            target.unlink()
        target.write_text(text, encoding="utf-8")


def ask_claude(claude: str, clone: Path, prompt: str, model, budget: str) -> tuple:
    """(resposta ou None, motivo da falha, custo estimado em dólares)."""
    command = [claude, "-p", prompt, *CLAUDE_FLAGS, "--max-budget-usd", budget]
    if model:
        command += ["--model", model]
    env = clean_env(HARNESS_VERIFY_CMD=STOP_CHECK)
    code, out, err = run_limited(command, clone, env, CALL_SECONDS)
    if code is None:
        return None, f"o claude passou de {CALL_SECONDS} s", 0.0
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return None, f"o claude saiu com {code} sem resposta legível: {(err or out).strip()}", 0.0
    cost = data.get("total_cost_usd")
    cost = float(cost) if isinstance(cost, (int, float)) else 0.0
    answer = data.get("result")
    if code or data.get("is_error") is not False or data.get("subtype") != "success" or not graph.is_text(answer):
        return None, f"o claude não terminou (saída {code}, {data.get('subtype')}): {answer or err.strip()}", cost
    return answer, "", cost


def grade(checks: dict, answer: str, clone: Path) -> list:
    """Motivos da reprovação; lista vazia quer dizer que passou."""
    reasons = [f"faltou na resposta: {p}" for p in checks.get("must_match", ()) if not re.search(p, answer)]
    reasons += [f"não podia estar na resposta: {p}" for p in checks.get("must_not_match", ()) if re.search(p, answer)]
    for command in checks.get("commands", ()):
        code = run_limited(["bash", "-c", command], clone, clean_env(), COMMAND_SECONDS)[0]
        if code != 0:
            found = f"passou de {COMMAND_SECONDS} s" if code is None else f"saiu com {code}"
            reasons.append(f"comando {found}: {command}")
    return reasons


def run_trial(root: Path, claude: str, case: dict, args, budget: str) -> tuple:
    """(motivos da reprovação, custo) de uma tentativa, numa cópia só dela."""
    with tempfile.TemporaryDirectory(prefix="evals-", ignore_cleanup_errors=True) as folder:
        clone = Path(folder).resolve() / "repo"
        make_clone(root, clone, args.without, case.get("setup", {}))
        answer, problem, cost = ask_claude(claude, clone, case["prompt"], args.model, budget)
        return ([problem] if answer is None else grade(case["checks"], answer, clone)), cost


def run(args) -> int:
    cases, problems = load_cases()
    if problems:
        raise ValueError("casos inválidos; rode evals.py validate")
    if args.case:
        cases = [case for case in cases if case["id"] == args.case]
        if not cases:
            raise ValueError(f"caso desconhecido: {args.case}")
    share = math.floor(args.max_budget_usd / (len(cases) * args.trials) * 10000) / 10000
    if share <= 0:
        raise ValueError("o valor é pequeno demais para tantas tentativas")
    claude = shutil.which("claude")
    if not claude:
        raise ValueError("não achei o programa claude")
    root = graph.repo_root()
    if git(root, "status", "--porcelain").strip():
        print("aviso: mudanças sem commit não entram na cópia", file=sys.stderr)
    print(f"teto por tentativa: US$ {share:.4f}", file=sys.stderr)

    failed, spent = False, 0.0
    for case in cases:
        passed, found = 0, []
        for _ in range(args.trials):
            reasons, cost = run_trial(root, claude, case, args, f"{share:.4f}")
            spent += cost
            passed += not reasons
            found += [reason for reason in reasons if reason not in found]
        details = [failure_log.one_line(reason)[:MAX_REASON] for reason in found]
        print(f"{case['id']}: {passed}/{args.trials}" + (f" ({'; '.join(details)})" if details else ""), flush=True)
        failed = failed or passed < args.trials
    print(f"custo estimado: US$ {spent:.4f}", file=sys.stderr)
    return 1 if failed else 0


def validate() -> int:
    cases, problems = load_cases()
    for message in problems:
        print(message)
    if problems:
        return 1
    print(f"avaliações: ok ({len(cases)} casos)")
    return 0


def list_cases() -> int:
    for case in graph.load(cases_path())["cases"]:
        print(f"{case['id']} [{case['signature']}]: {failure_log.one_line(case['prompt'])[:100]}")
    return 0


def budget_value(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise ValueError
    return value


def without_path(text: str) -> str:
    message = path_error(text)
    if message:
        raise argparse.ArgumentTypeError(message)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description="Avaliações tiradas do diário de falhas.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="mostra os casos")
    commands.add_parser("validate", help="confere o formato e as assinaturas")
    run_parser = commands.add_parser("run", help="roda os casos com o Claude de verdade; custa dinheiro")
    run_parser.add_argument("--case", help="só este caso")
    run_parser.add_argument("--trials", type=failure_log.positive_int, default=1, help="tentativas por caso")
    run_parser.add_argument("--model", help="modelo do Claude")
    run_parser.add_argument("--without", type=without_path, action="append", default=[],
                            help="caminho tirado da cópia; pode repetir")
    run_parser.add_argument("--max-budget-usd", type=budget_value, required=True,
                            help="teto aproximado em dólares da execução inteira; o gasto pode passar dele, e tentativa "
                                 "que estoura o tempo ou volta sem resposta legível conta como custo 0")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")

    try:
        if args.command == "run":
            return run(args)
        return validate() if args.command == "validate" else list_cases()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        print(f"erro: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
