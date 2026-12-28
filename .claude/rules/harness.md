# Harness: o que roda sozinho e o que fazer à mão

## Limites do trabalho

Os números vêm de `.harness/graph.json` e são aplicados por `.claude/hooks/stop_verify.py` e `.harness/bin/loop_guard.py`:

- A verificação ao terminar para depois de 8 tentativas, de 3 erros iguais seguidos, de um vaivém A-B-A-B (dois erros que se alternam) ou de 45 minutos.
- O tempo máximo é de 300 segundos por verificação.
- Cada volta de uma etapa que falhou (`verify_loop` ou `fresh_evaluator`) pode acontecer 2 vezes.
- Turnos por agente, no cabeçalho de cada um em `.claude/agents/`: `builder` 60, `test-writer` 60, `supervisor` 40.

Esses limites substituem um teto em dinheiro; não são um teto em dinheiro. Numa execução por script, usar `claude -p --max-budget-usd <valor>`.

Quando um limite para o laço, o trabalho para: contar ao dono o que foi tentado e o que falta decidir. O contador zera sozinho quando a verificação passa ou quando começa uma nova resposta.

## Vereditos e diário

- Um REJECT do `supervisor` é final. `.claude/hooks/supervisor_verdict.py` leva o trabalho para a quarentena, sem perguntar à sessão. Na etiqueta `tree` ele vale como FAIL, e nada é descartado.
- `.harness/failure-log.jsonl` recebe linhas por `python3 .harness/bin/failure_log.py add`; `python3 .harness/bin/typecheck.py` acusa linha malformada.

## Onde os ganchos não rodam

Numa conversa dentro de um Projeto do claude.ai, nada de `.claude/settings.json` vale: nem ganchos, nem permissões. Fazer à mão o que eles fariam:

- antes de terminar: `bash .harness/bin/verify.sh`;
- a cada volta: `python3 .harness/bin/loop_guard.py edge <nó> --run <id>`; saída 3 significa parar;
- antes de cada agente: `python3 .harness/bin/snapshot.py take <etiqueta> --scope <caminhos>`;
- depois de um REJECT: `python3 .harness/bin/snapshot.py discard <etiqueta>`.

As skills também não carregam ali. O passo a passo é o da skill `run-graph`: ler `.claude/skills/run-graph/SKILL.md`.
