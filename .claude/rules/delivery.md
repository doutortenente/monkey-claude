# Entrega: do commit ao merge

## Ordem

1. Trabalhar no ramo da sessão, com commits pequenos. Quem faz commit é a sessão principal.
2. Skill `handoff`: ela atualiza `.harness/progress.md` e `.harness/features.json`. Linha nova no diário de falhas entra por `python3 .harness/bin/failure_log.py add`.
3. `bash .harness/bin/verify.sh`.
4. Tarefa feita com agentes: agente `supervisor`, pedindo o veredito da etiqueta `tree` (a árvore inteira).
5. Commit e `git push -u origin <ramo>`. Em seguida, `python3 .harness/bin/snapshot.py delivered` diz se o commit é igual ao disco.
6. PR.
7. Merge, só quando o dono pediu.

## Na nuvem

- `gh pr` falha, porque o proxy recusa GraphQL. Usar a ferramenta GitHub da sessão ou `gh api`.
- PR: `gh api repos/{owner}/{repo}/pulls -f title=<título> -f head=<ramo> -f base=main`.
- PR aberto como rascunho sai do rascunho antes do merge (ferramenta GitHub `update_pull_request`, com `draft: false`): o GitHub não mescla rascunho.
- Merge: `gh api -X PUT repos/{owner}/{repo}/pulls/{n}/merge -f merge_method=merge`, ou a ferramenta GitHub `merge_pull_request`.
