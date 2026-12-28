---
description: "Roda a verificação e explica o resultado"
disable-model-invocation: true
allowed-tools: Bash(bash .harness/bin/verify.sh --report) Bash(true)
---

Resultado da verificação do repositório, rodada agora:

!`bash .harness/bin/verify.sh --report || true`

Explicar esse resultado ao dono em português simples, sem jargão:

1. O que passou.
2. O que falhou, com o nome do arquivo quando aparecer.
3. A consequência prática: dá para entregar ou não.
4. O próximo passo recomendado.

Não pedir ao dono que leia código, revise arquivo ou rode comando: o próximo passo é algo que a sessão faz ou uma decisão dele.

Usar só o que está na saída acima. Não rodar a verificação de novo e não corrigir nada sem pedido do dono.
