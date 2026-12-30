# Passagem de bastão

## Agora

- O harness (as verificações que cercam o Claude Code) está ligado e ainda incompleto, segundo o dono; ainda não há aplicação.
- Uma verificação só confere tudo: `bash .harness/bin/verify.sh` (lint, formatos, grafo e testes).
- Auditoria com o plugin repo-harness-architect em 2026-12-28: nível 7; grafo de entrega `VALID`, com 5 ondas.
- Provado em sessões de teste, em 2026-12-28: a verificação ao terminar a resposta bloqueia quando há erro; a checagem ao editar acusa arquivo quebrado.
- Nenhuma regra ou gancho proíbe comando ou arquivo. O veredito do supervisor é lido e cumprido pela sessão principal.

## Próximo

- GitHub: instalar o aplicativo do Claude e guardar o segredo `CLAUDE_CODE_OAUTH_TOKEN`; sem isso `.github/workflows/claude.yml` não responde.
- Rodar as avaliações com o Claude de verdade; nenhuma rodou ainda.
- Começar a aplicação. O passo dela entra em `.harness/bin/verify.sh`, no lugar marcado por um comentário.
- Quando houver aplicação: ligar o servidor dela em `.harness/bin/init.sh`, no lugar marcado, e testar com a skill `browser-test`.
- Sem fazer: `isolation` nos agentes (cada um numa cópia separada), porque em 2026-12-30 a conversa de Projeto recusou abrir agente assim (`Permission to use Agent with isolation:* has been denied`); e sandbox (área isolada para comandos), que é uma restrição e depende do dono.

## Histórico

- 2026-12-30: leitura da documentação oficial e acerto do que a contradizia: `typecheck.py` recusava campos oficiais. Entraram `init.sh`, a skill `browser-test` e o teto de turnos no `claude.yml`.
- 2026-12-29: textos e checagens acertados com a documentação oficial, testes que falhavam corrigidos, memória para `builder` e `test-writer`, avaliações, `REVIEW.md` e verificação no GitHub. A pedido do dono, saíram as proibições: as regras que negavam arquivos e comandos e o gancho que recusava o relatório do supervisor e descartava trabalho sozinho.
- 2026-12-28: primeira entrega do harness: verificação, ganchos, agentes, skills, comandos, regras e diário de falhas. Por ordem do dono, saíram antes da entrega o guarda de comandos do terminal, o portão de merge e as regras que pediam autorização.
- 2026-11-26: repositório recomeçado do zero (commit `228994b`).
