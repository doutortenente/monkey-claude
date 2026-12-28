#!/usr/bin/env bash
# Verificação completa do repositório: lint, formatos, grafo e testes.
# Uso: bash .harness/bin/verify.sh [--quick|--report]
#   --quick   pula os testes
#   --report  mostra o código de saída na última linha e sempre sai com 0
# HARNESS_TEST_JOBS: quantos arquivos de teste rodam ao mesmo tempo (padrão: 4, ou o
# número de processadores se for menor; 1 roda um de cada vez).
set -u

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." >/dev/null || exit 1

usage="uso: bash .harness/bin/verify.sh [--quick|--report]"

if [ -n "${HARNESS_VERIFY_ACTIVE:-}" ]; then
  echo "[verify] verificação dentro de verificação recusada"
  exit 3
fi

quick=0
report=0
for option in "$@"; do
  case "$option" in
    --quick) quick=1 ;;
    --report) report=1 ;;
    -h|--help) echo "$usage"; exit 0 ;;
    *) echo "opção desconhecida: $option" >&2; echo "$usage" >&2; exit 2 ;;
  esac
done

processors="$(nproc 2>/dev/null || echo 1)"
jobs="${HARNESS_TEST_JOBS:-$((processors < 4 ? processors : 4))}"
case "$jobs" in
  0*|*[!0-9]*) echo "HARNESS_TEST_JOBS precisa ser um inteiro a partir de 1" >&2; exit 2 ;;
esac

export HARNESS_VERIFY_ACTIVE=1
export PYTHONDONTWRITEBYTECODE=1

failed=""

# run_step <nome> <comando...>: roda sempre, mesmo depois de uma falha.
run_step() {
  local name="$1" output
  shift
  if output="$("$@" 2>&1)"; then
    echo "[verify] $name: ok"
  else
    echo "[verify] $name: FALHOU"
    printf '%s\n' "$output" | tail -n 60
    failed="${failed:+$failed, }$name"
    return 1
  fi
}

# Um processo por arquivo de teste. Mostra só os arquivos que falharam, sempre em ordem de
# nome: o gancho de fim de resposta reconhece um erro repetido pelo texto. Um arquivo que
# não rodou nenhum teste conta como falha, e um teste numa subpasta, que não rodaria, também.
run_tests() {
  local files=(.harness/tests/test*.py) file name ran total=0 bad="" misplaced
  misplaced="$(find .harness/tests -mindepth 2 -name 'test*.py' | LC_ALL=C sort)"
  if [ ! -e "${files[0]}" ]; then
    echo "nenhum arquivo de teste em .harness/tests"
    return 1
  fi
  printf '%s\0' "${files[@]##*/}" | xargs -0 -P "$jobs" -I '{}' sh -c '
    python3 -m unittest discover -s .harness/tests -p "$1" >"$2/$1.log" 2>&1 && : >"$2/$1.ok"
  ' sh '{}' "$work"
  for file in "${files[@]}"; do
    name="${file##*/}"
    ran="$(sed -n 's/^Ran \([0-9][0-9]*\) tests\{0,1\} in .*/\1/p' "$work/$name.log" | tail -n 1)"
    total=$((total + ${ran:-0}))
    if [ ! -e "$work/$name.ok" ] || [ "${ran:-0}" -eq 0 ]; then
      bad="${bad:+$bad, }$name"
      echo "== $name"
      cat "$work/$name.log"
      [ "${ran:-0}" -gt 0 ] || echo "nenhum teste rodou neste arquivo"
    fi
  done
  echo "$total" >"$work/total"
  if [ -n "$bad$misplaced" ]; then
    [ -z "$bad" ] || echo "arquivos com falha: $bad"
    [ -z "$misplaced" ] || printf '%s\n' "$misplaced" |
      sed 's|$|: este teste não roda nesta pasta; mova o arquivo para `.harness/tests/`|'
    echo "Ran $total tests no total"
    return 1
  fi
}

run_step lint python3 .harness/bin/lint.py
run_step formatos python3 .harness/bin/typecheck.py
run_step grafo python3 .harness/bin/graph.py validate
if [ "$quick" -eq 0 ]; then
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap '[ -z "${work:-}" ] || rm -rf -- "$work"' EXIT
  work="$(mktemp -d)" || exit 1
  if run_step testes run_tests; then
    echo "[verify] total: $(cat "$work/total") testes"
  fi
fi

# Aplicação futura: quando houver código de aplicação, acrescente aqui um passo por
# checagem (testes, tipos, build). Exemplo:
#   run_step app npm --prefix app test

code=0
if [ -z "$failed" ]; then
  echo "[verify] RESULTADO: OK"
else
  echo "[verify] RESULTADO: FALHOU ($failed)"
  code=1
fi

if [ "$report" -eq 1 ]; then
  echo "[verify] código de saída: $code"
  exit 0
fi
exit "$code"
