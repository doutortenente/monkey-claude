#!/usr/bin/env python3
"""Verificação automática ao fim de cada resposta (Stop).

Conteúdo que já passou não é verificado de novo. Falha devolve o erro para o agente corrigir,
até os limites de `.harness/graph.json` (loop_guard.py conta). No limite, a sessão para,
o diário de falhas ganha uma linha e o dono recebe um aviso.

Saída: sempre 0, com um JSON ou nada. Um erro interno vira aviso e não prende a sessão.
"""
import sys

sys.dont_write_bytecode = True

import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timezone

REASON_LINES = 60
REASON_CHARS = 4000
HALT_LINES = 5
LINE_CHARS = 200
TOOL_SECONDS = 20
CAUSES = {
    "same_error": "o mesmo erro se repetiu várias vezes seguidas",
    "oscillation": "as correções ficaram indo e voltando entre dois erros",
    "max_attempts": "o número máximo de tentativas acabou",
    "spend_minutes": "o tempo máximo de correção acabou",
}


DECIDE = "Falta você decidir: dar nova orientação ou parar aqui."
STEPS = {
    "lint": "lint, os erros de escrita no código",
    "formatos": "formatos, a estrutura dos arquivos do harness",
    "grafo": "grafo, a ordem das etapas do trabalho",
    "testes": "testes, os ensaios automáticos",
}
# Lines that say nothing about the cause: headings, dots, rulers, call traces and quoted code.
NOISE = re.compile(r"\[verify\] .*|== .*|[.FEsxu]+|[=~^-]+|\s.*|Traceback .*|Ran \d+ tests? .*|FAILED \(.*|arquivos com falha: .*")


def warn(text):
    """Message for the owner: what happened, never a command to run or a file to read."""
    return {"systemMessage": f"Harness: {text}"}


def error_lines(output):
    """The first lines of the real error in the output of the verification."""
    lines = [line.rstrip() for line in output.splitlines() if line.strip() and not line.rstrip().endswith(": ok")]
    found = [line for line in lines if not NOISE.fullmatch(line)] or lines or ["a verificação não disse o motivo"]
    return [line[:LINE_CHARS] for line in found[:HALT_LINES]]


def failed_steps(output):
    names = re.findall(r"^\[verify\] (\w+): FALHOU$", output, re.M)
    return "Etapa que falhou: " + "; ".join(STEPS.get(name, name) for name in names) + ". " if names else ""


def last_lines(text, count):
    return "\n".join([line for line in text.splitlines() if line.strip()][-count:])


def fingerprint(root, lib):
    """Identity of all that the verification looks at: last commit, files and the two ledgers."""
    snapshot = lib.harness_module(root, "snapshot")
    _, head = lib.git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    total = hashlib.sha256(f"{head}\n{snapshot.content_fingerprint(root)}\n".encode())
    for name in snapshot.FINGERPRINT_EXCLUDE:
        path = root / name
        total.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else b"-")
    return total.hexdigest()


def valid_mark(data):
    return isinstance(data.get("fingerprint"), str) and isinstance(data.get("at"), str)


def run_script(root, script, *args, text=""):
    done = subprocess.run([sys.executable, str(root / ".harness/bin" / script), *args], cwd=root,
                          input=text.encode("utf-8", "replace"), capture_output=True, timeout=TOOL_SECONDS)
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"{script} {args[0]}: {detail[-1] if detail else done.returncode}")
    return done.stdout.decode("utf-8", "replace")


def handle(data):
    """The JSON object to print, or None."""
    if os.environ.get("HARNESS_VERIFY_ACTIVE"):
        return None
    tasks = data.get("background_tasks") or []
    if any(task.get("type") == "subagent" and task.get("status") == "running" for task in tasks):
        return None  # the work is not finished; the next stop verifies

    import hooklib as lib
    root = lib.repo_root()
    snapshot = lib.harness_module(root, "snapshot")
    state = snapshot.state_dir(root)
    last_pass, last_halt = state / "last-pass.json", state / "last-halt.json"

    def marked(path):
        return (snapshot.read_state(path, valid_mark) or {}).get("fingerprint")

    def mark(path, value):
        at = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
        snapshot.write_state(path, {"fingerprint": value, "at": at}, valid_mark)

    current = fingerprint(root, lib)
    if marked(last_pass) == current:
        return None
    if marked(last_halt) == current:
        return warn("a verificação continua falhando; nada mudou desde a última parada. "
                    "Peça à sessão que explique o erro em palavras simples. " + DECIDE)

    session = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:80] or "sessao"
    if data.get("stop_hook_active") is not True:
        run_script(root, "loop_guard.py", "reset", f"--run={session}")
    passed, output = lib.run_verify(root)
    try:
        answer = json.loads(run_script(root, "loop_guard.py", "record", f"--run={session}",
                                       f"--result={'pass' if passed else 'fail'}", text=output))
    except Exception as error:
        if passed:
            raise
        # Without the attempt counter the session must not be held: it could loop forever.
        found = "\n".join(error_lines(output))
        return warn(f"a verificação falhou e o contador de tentativas não funcionou, então a correção automática parou. "
                    f"{failed_steps(output)}O erro:\n{found}\nPeça à sessão que conserte o contador e continue. "
                    f"Detalhe técnico: {error}")
    if passed:
        mark(last_pass, current)
        return None
    if answer["decision"] == "retry":
        tail = last_lines(output, REASON_LINES)[-REASON_CHARS:]
        return {"decision": "block", "reason": f"Verificação falhou (tentativa {answer['attempt']} de "
                                               f"{answer['maxAttempts']}). Corrija a causa e termine de novo.\n{tail}"}

    cause = CAUSES.get(answer["cause"], "um limite de tentativas foi atingido")
    errors = error_lines(output)
    try:
        run_script(root, "failure_log.py", "add", "--node=verify_loop", "--layer=loop", f"--session={session}",
                   f"--signature={answer['signature']}",
                   f"--summary=a correção automática parou: {cause}. Erro: {errors[0]}",
                   "--action=aguardando o dono ou nova instrução")
        diary = "A falha está anotada no diário de falhas."
    except Exception as error:
        diary = f"A falha não pôde ser anotada no diário de falhas ({error})."
    mark(last_halt, fingerprint(root, lib))
    found = "\n".join(errors)
    return warn(f"a verificação não passou e a correção automática parou: {cause}. Tentativas: {answer['attempt']}. "
                f"{failed_steps(output)}O erro:\n{found}\n{diary} O trabalho não está pronto para entrega. "
                f"O que não foi enviado ao GitHub some quando esta sessão da nuvem fechar. "
                f"{DECIDE}")


def main():
    try:
        answer = handle(json.loads(sys.stdin.buffer.read()))
    except Exception as error:
        answer = warn("a verificação final não aconteceu. Peça à sessão que faça a verificação completa antes de "
                      f"entregar. Detalhe técnico: {error!r}")
    if answer:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
