---
name: browser-test
description: "Testa uma página ou aplicação web no navegador, como uma pessoa usaria: abre, clica, digita e tira foto da tela. Esta skill deve ser usada quando o dono pede 'teste no navegador', 'veja se a tela funciona' ou 'abra o site', e antes de dar por pronto um critério de aceite que aparece na tela. Não serve para código sem tela."
---

# Testar no navegador

Teste de código não vê a tela. Aqui a prova é o que uma pessoa veria.

## Passos

1. **Ligar a aplicação.** Rodar `bash .harness/bin/init.sh`: ele mostra o navegador disponível e, quando houver aplicação, liga o servidor. Sem aplicação, a skill serve só para uma página solta, aberta por endereço `file://`.
2. **Listar o que conferir.** Um item por critério de aceite, escrito como gesto: "clico em Salvar e o nome aparece na lista".
3. **Escolher a ferramenta.** Usar a primeira que existir:
   - ferramentas de navegador da própria sessão (Claude in Chrome ou um servidor MCP de navegador);
   - Playwright, um programa que comanda o navegador, se `node -e "require('playwright')"` sair com 0;
   - só o Chrome, que abre e fotografa mas não clica: `"$CHROME_PATH" --headless --no-sandbox --screenshot=/tmp/tela.png <endereço>`.
4. **Agir como uma pessoa.** Clicar e digitar pelo texto que aparece na tela, sem chamar funções da página. Fazer também um caminho de erro: campo vazio, valor inválido.
5. **Olhar a foto.** Abrir a imagem com a ferramenta `Read`. Conferir também os erros do console.
6. **Dar o resultado por critério**: passou ou falhou, com a foto que prova. Falhou: corrigir e repetir só o que falhou.

## Exemplo com Playwright

Salvar fora do repositório, em `/tmp/teste.js`, e rodar com `node /tmp/teste.js <endereço>`:

```js
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(String(error)));
  page.on('console', message => message.type() === 'error' && errors.push(message.text()));
  page.on('dialog', dialog => { console.log('AVISO: ' + dialog.message()); dialog.accept(); });
  await page.goto(process.argv[2]);
  await page.getByLabel('Nome').fill('Ana');
  await page.getByRole('button', { name: 'Salvar' }).click();
  await page.getByText('Ana', { exact: true }).waitFor({ timeout: 5000 });
  await page.screenshot({ path: '/tmp/tela.png', fullPage: true });
  await browser.close();
  console.log(errors.length ? 'ERROS: ' + errors.join(' | ') : 'sem erros');
  process.exit(errors.length ? 1 : 0);
})().catch(error => { console.error(String(error)); process.exit(1); });
```

## Limites

- Janela de aviso nativa (`alert`, `confirm`): a foto não a mostra. No Playwright, sem a linha `page.on('dialog', ...)` do exemplo, ela é fechada sozinha como "Cancelar". No Claude in Chrome, ela trava a página: evitar o clique que a abre.
- Fotos e scripts do teste ficam em `/tmp`. Só entra no repositório o que o dono pediu.
