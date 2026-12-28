# Passagem de bastão

## Agora

- O harness (as verificações que cercam o Claude Code) está completo e ligado; ainda não há aplicação.
- Uma verificação só confere tudo: `bash .harness/bin/verify.sh` (lint, formatos, grafo e testes).
- Auditoria com o plugin repo-harness-architect em 2026-12-28: nível 7; grafo de entrega `VALID`, com 5 ondas.
- Provado em sessões de teste, em 2026-12-28: leitura de `.env`, push forçado e `git reset --hard` negados; push comum passa; a verificação ao terminar a resposta bloqueia quando há erro; a checagem ao editar acusa arquivo quebrado; um REJECT do supervisor manda o trabalho para a quarentena.

## Próximo

- Começar a aplicação. O passo dela entra em `.harness/bin/verify.sh`, no lugar marcado por um comentário.

## Histórico

- 2026-12-28: primeira entrega do harness: verificação, ganchos, agentes, skills, comandos, regras e diário de falhas. Por ordem do dono, saíram antes da entrega o guarda de comandos do terminal, o portão de merge e as regras que pediam autorização.
- 2026-11-26: repositório recomeçado do zero (commit `228994b`).
