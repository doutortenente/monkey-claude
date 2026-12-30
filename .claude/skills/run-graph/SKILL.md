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
   - Deixar `.claude/agent-memory/` fora do escopo: a memória dos agentes não sai num descarte. Depois de um REJECT, conferir à mão o que o agente guardou ali.

4. **Onda 2.** Chamar `builder` e `test-writer` juntos, cada um com objetivo, critérios, escopo e etiqueta. Esperar os dois terminarem.

5. **`verify_loop`.** Rodar `bash .harness/bin/verify.sh`. Se falhar, gastar uma volta:

   `python3 .harness/bin/loop_guard.py edge verify_loop --run <id>`

   - Saída 0: nova foto e novo `builder`, com o diagnóstico completo.
   - Saída 3: acabaram as voltas. Parar, registrar com a skill `attribute-failure` e contar ao dono o que foi tentado.
   - Saída 1: nó errado ou grafo com defeito. Consertar o comando; não seguir sem contagem.

   Se algum critério de aceite aparece na tela, usar também a skill `browser-test` e guardar a foto como prova.

6. **`fresh_evaluator`.** Chamar o `supervisor`, um agente novo a cada vez, com o objetivo literal, as etiquetas e os escopos. Não incluir a opinião da sessão nem o relato dos agentes. Ele dá um veredito por etiqueta. Quando tudo estiver pronto para entregar, pedir no mesmo relatório o veredito `tree`; nesse caso, fazer antes a parte (a) do passo 8.

7. **Cumprir o veredito.** A sessão lê as linhas `VERDICT` do fim do relatório. Se faltar a linha de uma etiqueta, chamar um `supervisor` novo. FAIL e REJECT: registrar com a skill `attribute-failure`.
   - **PASS:** seguir.
   - **FAIL:** gastar uma volta com `python3 .harness/bin/loop_guard.py edge fresh_evaluator --run <id>`. A regra das saídas é a do passo 5. Na volta, repetir os passos 3 a 6.
   - **REJECT:** é final, sem recurso. Rodar `python3 .harness/bin/snapshot.py discard <etiqueta>`, que devolve o escopo ao estado da foto e guarda uma cópia na quarentena. Conferir em `python3 .harness/bin/snapshot.py list` se a linha da etiqueta termina em `descartado`.
   - Encerrar o agente rejeitado e nunca retomá-lo. Recomeçar exige agente novo, foto nova e uma volta de `edge fresh_evaluator`.

8. **`release_gate`.** Com a verificação verde e o PASS do `supervisor`, entregar na ordem de `.claude/rules/delivery.md`. A aprovação humana que o grafo pede (`approval: human`) é o próprio pedido do dono: vale sempre para o PR e, para o merge, só quando ele pediu. Não perguntar de novo.
   - (a) skill `handoff`, para os registros mudarem antes da avaliação, e `bash .harness/bin/verify.sh`;
   - (b) veredito `tree` do `supervisor`; vale a linha `VERDICT label=tree` do relatório, só para o conteúdo avaliado. Se um arquivo mudou depois, pedir de novo;
   - (c) commit e push; `python3 .harness/bin/snapshot.py delivered` mostra se o commit é igual ao disco;
   - (d) PR e, se o dono pediu, o merge.

## Contar ao dono

Dizer em poucas frases o que ficou pronto, a prova (comando e última linha), o que foi rejeitado e por quê, e o que falta.
