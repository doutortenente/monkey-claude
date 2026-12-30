---
paths:
  - .claude/**
  - .harness/**
  - .mcp.json
---

# Manutenção do harness

- **Documentação primeiro.** Antes de mudar gancho, permissão, agente ou skill, consultar a documentação oficial pelo servidor `context7`, biblioteca `/websites/code_claude`. Num Projeto do claude.ai, os servidores de `.mcp.json` não carregam: ler a página oficial com `curl -sSL https://code.claude.com/docs/en/<página>.md`. A memória do modelo pode estar velha.
- **A mudança vale na hora, na sessão que edita.** Escrever scripts e testes antes; `.claude/settings.json` por último.
- **Código de saída dos ganchos:** decisão é sempre saída 0 com JSON. A saída 2 bloqueia só em alguns eventos (`PreToolUse`, `Stop` e `SubagentStop`, por exemplo); em `PostToolUse` e `SessionStart`, só mostra o erro. A tabela está em `hooks.md`, "Exit code 2 behavior per event". Cuidado: `python3` já sai com 2 quando o script não existe.
- **Precisam de confiança na pasta:** `allow` em `.claude/settings.json`, e ganchos e servidores MCP definidos no cabeçalho de um agente do projeto, só valem depois que alguém aceita a pasta numa sessão aberta; na nuvem da Anthropic, `allow` não vale. Por isso os ganchos do harness ficam em `.claude/settings.json`.
- **O verificador aceita os campos oficiais.** Evento de gancho ou campo de cabeçalho novo na documentação: acrescentar em `HOOK_EVENTS`, `AGENT_FIELDS` ou `COMMAND_FIELDS`, no `.harness/bin/typecheck.py`.
- **`isolation: worktree` num agente:** a cópia nasce do ramo principal, não do ramo da sessão, a menos que `worktree.baseRef` seja `"head"`. Os agentes do harness não usam esse campo: a foto e o descarte trabalham na árvore da sessão.
- **Funções comuns dos ganchos** ficam em `.claude/hooks/hooklib.py`.
- **Quem faz commit é a sessão principal.** `builder` e `test-writer` não escrevem no git (commit, push, índice, ramo): o descarte de um REJECT devolve arquivos, não commits.
- **Só a biblioteca padrão do Python nos scripts do harness.** `.harness/bin/lint.py` recusa módulo de fora em `.harness/` e `.claude/hooks/`.
- **Teste com o Claude de verdade:** `claude -p "..." --model haiku --setting-sources project --max-turns <n>`, à mão. Cada chamada custa dinheiro; a suíte nunca faz isso.
- **Teste automático:** `.harness/bin/verify.sh` roda um processo por arquivo, até 4 ao mesmo tempo (`HARNESS_TEST_JOBS=1` roda um de cada vez). Por isso nenhum teste depende de terminar em pouco tempo. Os arquivos ficam direto em `.harness/tests/`: a verificação falha se achar um teste numa subpasta, onde ele não rodaria. Cada arquivo cria os próprios registros em pasta temporária. O diário e a passagem de bastão de verdade mudam a cada sessão.
- **Código de aplicação novo** entra como mais um passo em `.harness/bin/verify.sh`, no lugar marcado por um comentário.
