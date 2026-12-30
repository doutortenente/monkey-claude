# Harness: o que roda sozinho e o que fazer à mão

## Limites do trabalho

Os números vêm de `.harness/graph.json` e são aplicados por `.claude/hooks/stop_verify.py` e `.harness/bin/loop_guard.py`:

- A verificação ao terminar para depois de 8 tentativas, de 3 erros iguais seguidos, de um vaivém A-B-A-B (dois erros que se alternam) ou de 45 minutos.
- O tempo máximo é de 300 segundos por verificação.
- Cada volta de uma etapa que falhou (`verify_loop` ou `fresh_evaluator`) pode acontecer 2 vezes. A sessão conta cada uma, em qualquer ambiente, com `python3 .harness/bin/loop_guard.py edge <nó> --run <id>`.
- Turnos por agente, no cabeçalho de cada um em `.claude/agents/`: `builder` 60, `test-writer` 60, `supervisor` 40.

Esses limites substituem um teto em dinheiro; não são um teto em dinheiro. Numa execução por script, usar `claude -p --max-budget-usd <valor>`.

Quando um limite para o laço, o trabalho para: contar ao dono o que foi tentado e o que falta decidir. O contador zera sozinho quando a verificação passa ou quando começa uma nova resposta.

## Vereditos e diário

- O `supervisor` não tem as ferramentas de editar, mas tem o terminal, para rodar os testes. Pelo terminal daria para mudar arquivo: o "só lê" dele é instrução, não trava.
- O `supervisor` termina o relatório com as linhas `VERDICT`. Quem lê e cumpre é a sessão principal, em qualquer ambiente.
- Um REJECT é final: rodar `python3 .harness/bin/snapshot.py discard <etiqueta>`, que guarda uma cópia na quarentena. A etiqueta `tree` não tem foto: nela, um REJECT vale como FAIL.
- FAIL e REJECT: a sessão registra à mão no diário.
- `.harness/failure-log.jsonl` recebe linhas por `python3 .harness/bin/failure_log.py add`; `python3 .harness/bin/typecheck.py` acusa linha malformada.

## Onde os ganchos não rodam

Numa conversa dentro de um Projeto do claude.ai, e numa sessão da nuvem com mais de um repositório, os ganchos de `.claude/settings.json` não rodam. Fazer à mão o que eles fariam:

- ao começar: `bash .harness/bin/init.sh`, que mostra o mesmo resumo do gancho de início;
- depois de editar um arquivo: `python3 .harness/bin/lint.py <arquivo>` e `python3 .harness/bin/typecheck.py <arquivo>`;
- antes de terminar: `bash .harness/bin/verify.sh`;
- depois de um laço parado: registrar com `python3 .harness/bin/failure_log.py add`.

Num Projeto, as skills, os agentes e os comandos carregam. Se a skill `run-graph` não aparecer, ler `.claude/skills/run-graph/SKILL.md`. Regra com `paths` não carrega no começo: antes de mexer no harness, ler `.claude/rules/harness-maintenance.md`.
