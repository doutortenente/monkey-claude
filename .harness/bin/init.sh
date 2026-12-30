#!/usr/bin/env bash
# Começo de sessão num comando só: confere as ferramentas e mostra a situação do projeto.
# Serve onde o gancho de início não roda, como numa conversa dentro de um Projeto do claude.ai.
# Uso: bash .harness/bin/init.sh
# Fonte: https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents
set -u

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." >/dev/null || exit 1

for tool in git python3; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "[init] falta o programa $tool"
    exit 1
  fi
done

browser="${CHROME_PATH:-$(command -v google-chrome || command -v chromium || true)}"
if [ -n "$browser" ] && [ -x "$browser" ]; then
  echo "[init] navegador para testes: $browser"
else
  echo "[init] navegador para testes: não encontrado"
fi

printf '{"source":"init"}' | python3 .claude/hooks/session_start.py || exit 1

# Aplicação futura: quando houver código de aplicação, instale aqui as dependências, ligue o
# servidor de desenvolvimento e mostre o endereço dele. Exemplo:
#   npm --prefix app ci && (npm --prefix app run dev >/tmp/app.log 2>&1 &)
