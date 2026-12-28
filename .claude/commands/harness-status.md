---
description: "Mostra a situação do projeto e do harness"
disable-model-invocation: true
allowed-tools: Bash(python3 .harness/bin/status.py) Bash(python3 .harness/bin/graph.py validate) Bash(true)
---

Situação do repositório, lida agora:

!`python3 .harness/bin/status.py || true`

Grafo de entrega (a ordem das etapas de uma tarefa):

!`python3 .harness/bin/graph.py validate || true`

Resumir para o dono em até oito linhas, em português simples: onde o projeto está, o que falta, as últimas falhas e o próximo passo recomendado. Explicar em poucas palavras qualquer termo técnico que for inevitável.

Não pedir ao dono que leia código, revise arquivo ou rode comando: o próximo passo é algo que a sessão faz ou uma decisão dele.

Em cada falha, ler a linha "feito:". Se ela diz que foi corrigido, não recomendar conferir de novo. Se diz que está pendente (aguardando o dono, devolvido, descarte pendente), contar isso ao dono como pendência.

Reescrever cada falha em palavras comuns; termo como push, merge ou veredito só com explicação em poucas palavras.

A linha "recursos do harness conferidos" conta as partes do harness que têm checagem própria; não é a contagem de testes.

Usar só o que está nas saídas acima. Não mudar nenhum arquivo.
