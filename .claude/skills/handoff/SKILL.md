---
name: handoff
description: "Passa o bastão: atualiza a situação e os recursos do projeto antes de encerrar, para a próxima sessão continuar sem perguntar. Esta skill deve ser usada quando o dono diz 'encerre', 'até amanhã', 'salve o estado' ou 'pare por hoje', no fim de uma tarefa e antes de abrir o PR. Não serve para uma pausa no meio de uma etapa."
---

# Passar o bastão

A máquina da nuvem some depois da sessão. O que não foi enviado ao GitHub se perde.

**Na entrega, esta skill vem antes do veredito `tree` do `supervisor`:** o passo 2 pode mudar `.harness/features.json`, e o PASS vale só para o conteúdo que o `supervisor` avaliou.

## 1. Atualizar `.harness/progress.md`

Manter as três seções, nesta ordem, com no máximo 200 linhas no arquivo:

- `Agora`: o que está pronto e o que está pela metade, em poucas linhas.
- `Próximo`: os próximos passos, o mais importante primeiro.
- `Histórico`: uma linha por entrega, com data; a mais nova primeiro. Se o arquivo crescer demais, resumir as mais antigas.

Escrever só fatos conferidos. "Pronto" exige verificação verde nesta sessão. O repositório é público: nenhum segredo nem dado pessoal; escrever `o dono`.

## 2. Atualizar os recursos

Rodar `python3 .harness/bin/status.py --check-features --write`. O script roda a checagem de cada recurso e grava o resultado em `passes`. Um valor escrito à mão não dura: o script sobrescreve (`python3 .harness/bin/status.py --check-features --write`).

## 3. Verificar

Rodar `bash .harness/bin/verify.sh`. Se falhar e não houver tempo de corrigir, escrever a falha em `Agora` e contar ao dono.

## 4. Enviar

Fazer commit e push no ramo da sessão, com `.harness/progress.md`, `.harness/features.json` e `.harness/failure-log.jsonl` incluídos. Numa entrega, a ordem completa está em `.claude/rules/delivery.md`.

## 5. Contar ao dono

Em até cinco linhas: o que ficou pronto, a prova, o que falta e se tudo foi enviado.
