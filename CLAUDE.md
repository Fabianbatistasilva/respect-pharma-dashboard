# respect-pharma-dashboard

Duas partes:

- **Node (raiz):** scraper Playwright dos produtos do vendedor no Respect Pharma, relatório em HTML/MD/PDF e montagem do site estático em `public/` (`npm run publish:site` só copia arquivos para `public/`; o site vai ao ar quando `public/` é enviado ao GitHub).
- **Python (`comparador/`):** compara preços entre lojas, gera `comparador/data/painel.html`, `bot.json`, `venda.json` e `tabela-precos.pdf`. `monitor.py` acompanha preços e tem configuração de WhatsApp em `comparador/config.json`.

## Comandos

```powershell
npm ci; npm run install:browsers      # dependências e Chromium do Playwright
npm test                              # 16 testes (node --test)
npm run check                         # sintaxe dos scripts principais
cd comparador; C:\Python314\python.exe -B -m unittest discover -s tests   # 55 testes, só precisa do fpdf2
```

Os testes não acessam a rede.

## Cuidados

- `npm run scrape:respect` e o comparador acessam sites de terceiros: rode só quando a tarefa pedir dados novos.
- Envio de WhatsApp pelo `monitor.py` só para destino de teste autorizado.
- `git push` publica o site: só com autorização.
- `outputs/`, `reports/` e `.claude/` são gerados localmente e estão no `.gitignore`.
