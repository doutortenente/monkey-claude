#!/usr/bin/env python3
"""Situação do repositório no começo da sessão (SessionStart): autoteste rápido e passagem de bastão.

O texto impresso entra no contexto do agente. Não instala nada e não usa a rede.
Saída: sempre 0, com até 40 linhas de texto; um erro interno vira um JSON de aviso.
"""
import sys

sys.dont_write_bytecode = True

import json
import re

QUICK_SECONDS = 20
STATUS_SECONDS = 5
FAILING_LINES = 5
STATUS_LINES = 30
WIDTH = 200


def quick_check(lib, root):
    code, text = lib.run_limited(["bash", str(root / ".harness/bin/verify.sh"), "--quick", "--report"], root, QUICK_SECONDS)
    if code is None:
        return [f"autoteste rápido: passou de {QUICK_SECONDS} s e foi interrompido"]
    lines = [line for line in text.splitlines() if line.strip()]
    if code == 0 and "[verify] RESULTADO: OK" in lines:
        return ["autoteste rápido: ok"]
    if code:
        return [f"autoteste rápido: não rodou (saída {code})"] + lines[-1:]
    # Everything but the steps that passed and the closing lines, which repeat the failures.
    failing = [line for line in lines if not re.match(r"\[verify\] (.*: ok$|RESULTADO|código de saída)", line)]
    return ["autoteste rápido: FALHOU; veja tudo com bash .harness/bin/verify.sh --quick"] + failing[:FAILING_LINES]


def status(lib, root):
    code, text = lib.run_limited([sys.executable, str(root / ".harness/bin/status.py")], root, STATUS_SECONDS)
    if code != 0:
        return ["situação: não consegui montar o resumo; leia .harness/progress.md"]
    return text.splitlines()[:STATUS_LINES]


def summary(data):
    import hooklib as lib
    root = lib.repo_root()
    source = re.sub(r"[^\w-]", "", str(data.get("source") or "desconhecido"))[:20]
    lines = [f"[harness] início de sessão ({source})", *quick_check(lib, root), *status(lib, root),
             "Regras da casa: CLAUDE.md e .claude/rules/. Antes de terminar: bash .harness/bin/verify.sh. "
             "Passagem de bastão: .harness/progress.md."]
    return "\n".join(line[:WIDTH] for line in lines)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        text = summary(json.loads(sys.stdin.buffer.read()))
    except Exception as error:
        text = json.dumps({"systemMessage": f"Harness: o resumo de início de sessão não apareceu. Peça à sessão que retome "
                                            f"pela passagem de bastão. Detalhe técnico: {error!r}"})
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
