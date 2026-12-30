# monkey-claude

Repositório com o harness do Claude Code (as verificações que cercam o agente); ainda sem aplicação.

## abofles overrides

- Agents = auto

## Dono

- Falar em português do Brasil, com frases curtas. Termo técnico só com explicação em poucas palavras.
- O dono não programa: não pedir a ele que leia código ou rode comando.
- Cumprir o que ele pediu. Escolha da sessão não se escreve como ordem nem como decisão dele.
- Relatório curto e com prova: o comando rodado e a linha da saída que decide.
- O repositório é público: nos arquivos, escrever `o dono`, sem dado pessoal.

## Comandos

- `bash .harness/bin/verify.sh`: roda tudo (lint, formatos, grafo e testes). Com `--quick`, sem os testes.
- `bash .harness/bin/init.sh`: começo de sessão (ferramentas, autoteste rápido e situação).
- `python3 .harness/bin/status.py`: situação em até 30 linhas.
- `python3 .harness/bin/graph.py validate`: confere o grafo de entrega (a ordem das etapas de uma tarefa).
- Um arquivo de teste só: `python3 -m unittest discover -s .harness/tests -p test_graph.py`.
- `python3 .harness/bin/evals.py validate`: confere as avaliações (tarefas de prova tiradas de falhas reais). `run` chama o Claude de verdade e custa dinheiro: só quando o dono pede.
- Para o dono: `/harness-verify` e `/harness-status`, com o resultado explicado.

Só Python 3 e bash, sem nada para instalar.

## Mapa

- `.harness/bin/`: scripts de verificação, limites, foto da árvore e diário.
- `.harness/graph.json`: etapas da entrega e limites.
- `.harness/progress.md`, `.harness/features.json`, `.harness/failure-log.jsonl`: passagem de bastão, recursos e diário de falhas.
- `.harness/evals/`: casos das avaliações.
- `REVIEW.md`: o que a revisão de PR aponta.
- `.github/workflows/`: verificação em cada PR e resposta a `@claude` no GitHub.
- `.claude/hooks/`: ganchos, scripts que o Claude Code chama sozinho para conferir.
- `.claude/agents/`, `.claude/skills/`, `.claude/commands/`, `.claude/rules/`: agentes, roteiros, comandos do dono e regras.

## Começo e fim de sessão

- Se nenhum bloco `[harness] início de sessão` apareceu, rodar `bash .harness/bin/init.sh` e ler `.harness/progress.md`.
- Ao fim, usar a skill `handoff`. A máquina da nuvem some: o que não foi enviado ao GitHub se perde.
- Numa conversa dentro de um Projeto do claude.ai, ou numa sessão da nuvem com mais de um repositório, os ganchos não rodam: o que fazer à mão está em `.claude/rules/harness.md`.

## Trabalho

- Tarefa com várias etapas: skill `run-graph`. Tarefa pequena: fazer direto.
- Coisa que aparece na tela: skill `browser-test`.
- Falha que parou o trabalho: skill `attribute-failure`.
- Veredito do `supervisor`: a sessão principal lê, registra FAIL e REJECT e, num REJECT, descarta o trabalho.
- Commit, PR e merge: `.claude/rules/delivery.md`.

## O que roda sozinho

`.claude/settings.json` e `.claude/hooks/` cuidam disto, sem depender de memória:

- Resumo no início da sessão: `.claude/hooks/session_start.py`.
- Verificação ao terminar cada resposta: `.claude/hooks/stop_verify.py`.
- Lint e formato de cada arquivo editado: `.claude/hooks/post_edit_check.py`.
