---
name: attribute-failure
description: "Classifica uma falha na camada que a causou e registra no diário de falhas. Esta skill deve ser usada quando o dono pergunta 'por que falhou', pede 'registre a falha' ou 'o que deu errado', quando o laço de correção parou no limite, ou depois de um REJECT ou FAIL do supervisor. Não serve para erro corrigido na mesma tentativa."
---

# Atribuir uma falha à camada certa

Registrar a causa muda o que vem depois: consertar o código resolve uma falha, consertar a camada evita a próxima.

## 1. Ver se já está registrada

Rodar `python3 .harness/bin/failure_log.py tail`. Onde os ganchos rodam, a parada do laço ao terminar a resposta entra sozinha. O resto se registra à mão pelo passo 3: FAIL e REJECT do `supervisor`, em qualquer ambiente, e a parada do laço onde os ganchos não rodam. Não repetir uma linha que já existe para a mesma falha.

## 2. Achar a camada

Responder na ordem e parar no primeiro "sim". Buscar a primeira causa, não o último sintoma.

1. A instrução estava errada, vaga ou contraditória? `prompt`
2. Faltava uma informação que o agente não tinha como saber? `context`
3. Uma ferramenta, permissão, script ou teste falhou ou enganou? `harness`
4. Houve repetição sem avançar? `loop`
5. A ordem, a divisão ou a dependência das tarefas estava errada? `graph`

Exemplo: o builder errou três vezes porque o plano não dizia o formato da data. O sintoma é repetição; a causa é `prompt`.

## 3. Registrar

`python3 .harness/bin/failure_log.py add --node <nó> --layer <camada> --summary "..." --action "..."`

- `--node`: etapa do grafo onde a falha apareceu (`plan`, `implement`, `write_tests`, `verify_loop`, `fresh_evaluator`, `release_gate`), ou `none` fora do grafo.
- `--summary`: o que aconteceu, com a prova, em uma frase.
- `--action`: a mudança que evita a repetição, não "tentar de novo".
- Não escrever segredo nem dado pessoal: o diário é público.

Registrar só falha real. Teste que falhou e foi corrigido na mesma volta não entra.

## 4. Conferir

A linha entra no diário `.harness/failure-log.jsonl` pelo script. Rodar agora, à mão, `python3 .harness/bin/failure_log.py validate`: ele acusa linha quebrada. A verificação faz a mesma conferência por `python3 .harness/bin/typecheck.py`.

Contar ao dono, em linguagem simples: o que falhou, a causa e o que muda.
