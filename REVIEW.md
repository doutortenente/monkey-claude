# Instruções de revisão

Escrever os comentários em português do Brasil, com frases curtas.

## O que é Important

- Segredo ou dado pessoal em qualquer arquivo. O repositório é público: o texto diz `o dono`.
- Gancho que decide com código de saída diferente de 0, em vez de saída 0 com JSON.
- Teste apagado, pulado ou afrouxado para a verificação passar.
- Documentação que descreve comando, arquivo, limite ou comportamento diferente do que o código faz.
- Escolha da sessão escrita como ordem ou decisão do dono.

O resto é Nit, no máximo.

## Sempre conferir

- Texto que o dono lê está em português simples, com termo técnico explicado, e não pede que ele leia código ou rode comando.
- Scripts em `.harness/` e `.claude/hooks/` usam só a biblioteca padrão do Python e bash.
- Número repetido na documentação é igual ao de `.harness/graph.json` ou ao do cabeçalho do agente.
- Teste cria os próprios registros em pasta temporária e não lê o diário nem a passagem de bastão de verdade.
- Nenhum teste chama o Claude de verdade: cada chamada custa dinheiro.
- `.claude/settings.json` não usa `allow`, e nenhum agente tem ganchos no cabeçalho: os dois só valem depois que alguém aceita a pasta, e na nuvem isso não acontece com o `allow`.

## Prova

Todo achado sobre comportamento cita arquivo e linha do código, não só o nome da função.

## Não comentar

- O que `bash .harness/bin/verify.sh` já acusa: lint, formato e testes que falham.
- Linhas antigas de `.harness/failure-log.jsonl` e do `Histórico` em `.harness/progress.md`: são registro do passado.
- Preferência de estilo ou de nome que nenhuma regra do repositório pede.
- No máximo cinco Nits por revisão.
