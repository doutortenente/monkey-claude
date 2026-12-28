---
name: run-graph
description: "Conduz uma tarefa de várias etapas pelo grafo de entrega: plano, builder e test-writer em paralelo, verificação com limite, supervisor e portão de entrega. Esta skill deve ser usada quando o dono pede 'implemente', 'construa', 'crie o recurso', 'faça de ponta a ponta', ou quando a tarefa mexe em mais de um arquivo e precisa de testes. Não serve para pergunta, leitura ou ajuste de uma linha."
---

# Conduzir uma tarefa pelo grafo

O grafo fica em `.harness/graph.json`: a ordem das etapas, quem executa cada uma e os limites. A sessão principal conduz, os agentes executam, os scripts contam os limites.

**Tarefa que cabe numa etapa só:** não usar o grafo. Fazer direto e rodar `bash .harness/bin/verify.sh`.

## Passos

1. **Preparar.** Escolher o nome da execução, `<assunto>-<n>`, só com letras sem acento, números, `_` e `-`. Usar o mesmo nome até o fim. Ver as ondas com `python3 .harness/bin/graph.py waves`.

2. **`plan`.** Escrever:
   - o objetivo com as palavras do dono, sem reescrever;
   - os critérios de aceite, cada um possível de conferir;
   - o escopo do `builder` e o do `test-writer`, sem nenhum arquivo em comum.

3. **Tirar as fotos.** Antes de iniciar cada agente:

   `python3 .harness/bin/snapshot.py take <agente>-<n> --scope <caminhos>`

   - Tirar as duas fotos da onda antes de iniciar o primeiro agente.
   - Usar uma etiqueta nova a cada volta: `builder-1`, `builder-2`. Se a etiqueta já existe, usar o número seguinte.
   - Escolher o menor escopo que serve: num REJECT, tudo o que mudou dentro dele desde a foto sai.
   - Não editar arquivos do escopo enquanto o agente trabalha: essa edição sairia junto.

4. **Onda 2.** Chamar `builder` e `test-writer` juntos, cada um com objetivo, critérios, escopo e etiqueta. Esperar os dois terminarem.

5. **`verify_loop`.** Rodar `bash .harness/bin/verify.sh`. Se falhar, gastar uma volta:

   `python3 .harness/bin/loop_guard.py edge verify_loop --run <id>`

   - Saída 0: nova foto e novo `builder`, com o diagnóstico completo.
   - Saída 3: acabaram as voltas. Parar, registrar com a skill `attribute-failure` e contar ao dono o que foi tentado.
   - Saída 1: nó errado ou grafo com defeito. Consertar o comando; não seguir sem contagem.

6. **`fresh_evaluator`.** Chamar o `supervisor`, um agente novo a cada vez, com o objetivo literal, as etiquetas e os escopos. Não incluir a opinião da sessão nem o relato dos agentes. Ele dá um veredito por etiqueta. Quando tudo estiver pronto para entregar, pedir no mesmo relatório o veredito `tree`; nesse caso, fazer antes a parte (a) do passo 8.

7. **Cumprir o veredito.**
   - **PASS:** seguir.
   - **FAIL:** gastar uma volta com `python3 .harness/bin/loop_guard.py edge fresh_evaluator --run <id>`. A regra das saídas é a do passo 5. Na volta, repetir os passos 3 a 6.
   - **REJECT:** é final, sem recurso. O gancho já mandou o trabalho para a quarentena. Conferir em `python3 .harness/bin/snapshot.py list` se a linha da etiqueta termina em `descartado`. Se terminar em `ativo` (sessão sem ganchos, ou falha), rodar `python3 .harness/bin/snapshot.py discard <etiqueta>`.
   - Encerrar o agente rejeitado e nunca retomá-lo. Recomeçar exige agente novo, foto nova e uma volta de `edge fresh_evaluator`.

8. **`release_gate`.** Com a verificação verde e o PASS do `supervisor`, entregar o que a tarefa pede, na ordem de `.claude/rules/delivery.md`:
   - (a) skill `handoff`, para os registros mudarem antes da avaliação, e `bash .harness/bin/verify.sh`;
   - (b) veredito `tree` do `supervisor`; a última linha de `python3 .harness/bin/snapshot.py list` mostra se ele vale para o conteúdo atual;
   - (c) commit e push; `python3 .harness/bin/snapshot.py delivered` mostra se o commit é igual ao disco;
   - (d) PR e, quando a tarefa pede, o merge.

## Contar ao dono

Dizer em poucas frases o que ficou pronto, a prova (comando e última linha), o que foi rejeitado e por quê, e o que falta.
