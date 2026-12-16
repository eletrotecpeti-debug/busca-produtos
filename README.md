# Busca Peças

**Ordem da busca:** primeiro o **Telecontrol** (preço de posto autorizado). Se a peça não estiver lá, ou não tiver preço, o serviço busca o anúncio mais barato no **Mercado Livre** e na **Shopee**.

## Uso principal: `/api/peca`

```
GET /api/peca?q=hélice ventilador mondial 40cm
→ {"fonte": "telecontrol", "marca": "mondial", "referencia": "0064-34",
   "descricao": "HELICE 6 PAS 40CM NV-41-6P PRETA", "preco": 7.1, "produto": "...", "outras_opcoes": [...]}

GET /api/peca?q=hélice ventilador arno 40cm
→ {"fonte": "mercadolivre", "link": "https://produto.mercadolivre.com.br/MLB-...", "preco": 45.0,
   "telecontrol": "Marca não informada ou não atendida no Telecontrol."}
```
Se não achar em lugar nenhum, a resposta vem com status 404.

`/api/link` segue a mesma ordem e devolve só texto. Se achar no Telecontrol, devolve
`TELECONTROL | MONDIAL | 0064-34 | HELICE 6 PAS 40CM NV-41-6P PRETA | R$ 7,10`. Se não achar, devolve o link do anúncio.

## Telecontrol: configuração

No arquivo `.env`, na pasta do projeto:
```
TELECONTROL_LOGIN=seu-login
TELECONTROL_SENHA=sua-senha
```
O serviço entra sozinho, num navegador sem janela, guarda a sessão em `telecontrol_sessao.json` e entra de novo quando ela expira.
Na instalação, rode uma vez: `python -m playwright install chromium`.

### Como escrever a busca para o Telecontrol

O serviço precisa saber a **marca**. Coloque o nome dela na busca (ou use `&marca=`). Com o **modelo** do aparelho, a busca fica bem mais precisa.

| Fábrica | Situação | Como ela nomeia as peças | Melhor forma de buscar |
|---|---|---|---|
| Mondial | com preço | abrevia: MT = motor, GRD = grade, CHA/CHV = chave, CB = cabo, CP = carcaça; modelo entre colchetes [SC] | `motor secador mondial sc-10`, `helice mondial nv-41` |
| Ventisol | com preço, mas muitas peças do catálogo estão sem preço | nomes por extenso, `HELICE 40 TURBO 10P` | `capacitor 5uf ventisol`, `helice 40 ventisol` |
| Gama Italy | com preço | por extenso, cita o modelo (`PRANCHA KERATION`) | `resistencia prancha gama keration` |
| IBBL | com preço (parte) | cita o modelo (HD5, FR, AVANTI) | `torneira ibbl hd5`, `termostato ibbl` |
| Itatiaia | com preço (parte) | modelo + cor (`PORTA NEW DREAM PTM`) | `puxador itatiaia waves` |
| Esmaltec | catálogo sim, preço quase nunca | | vai quase sempre para ML/Shopee |
| Multilaser, Cadence/Oster | tabela de preços bloqueada | | vai direto para ML/Shopee |
| Makita | tela de preços diferente (ainda não integrada) | | vai direto para ML/Shopee |
| Arno e outras | não atendidas nesse login | | vai direto para ML/Shopee |

Como o serviço procura dentro de cada fábrica:
1. Se houver **modelo** (NV-41, SC-10, HD5), acha o produto, lista todas as peças dele e filtra pelo nome da peça. Esse é o caminho mais preciso.
2. Sem modelo, procura o nome da peça no catálogo e confere o preço de cada resultado.
3. Dá preferência a peças cujo nome **começa** pela peça buscada. Assim, "hélice" escolhe a `HELICE 6 PAS 40CM`, e não o `BOTAO DA HELICE`, que é mais barato.
4. Se a peça está no catálogo, mas o portal responde "Peça Não Encontrada" na tabela de preços, o serviço considera que ela não está disponível e passa para o Mercado Livre e a Shopee.


Você digita um produto ou uma peça, por exemplo "hélice ventilador Arno 40cm" ou "arruela secador Mondial SC-10". O serviço busca no Mercado Livre e na Shopee e devolve o link do anúncio mais barato de cada um. Ele funciona como página de busca e como API.

## Como ele escolhe o mais barato

1. Busca o produto no Google Shopping Brasil, do mais barato ao mais caro, e separa os anúncios do Mercado Livre e da Shopee. No modo de APIs oficiais, pede os 50 primeiros anúncios direto a cada marketplace.
2. Descarta os anúncios cujo título não tenha todas as palavras da busca. Acentos e maiúsculas não contam. Números precisam ser exatos, então "40" não aceita "140". Isso tira da lista capas, adesivos e peças de outros modelos que aparecem primeiro por serem baratos.
3. Descarta os títulos que tenham alguma palavra listada em `excluir`.
4. Devolve o anúncio mais barato que sobrou em cada marketplace e indica qual dos dois é o menor.

**Dica:** quanto mais exata a busca (marca + peça + modelo/tamanho), melhor o resultado. Se não vier nada, tire uma palavra ou use `estrito=false`.

## 1. Credencial (uma vez só)

### Modo simples: SerpApi (recomendado)

Você não precisa de conta de desenvolvedor no Mercado Livre nem na Shopee.

A chave do SerpApi já está no `app.py`, então não precisa configurar nada.
Para trocar de chave, coloque a nova em `SERPAPI_KEY` no arquivo `.env` ou direto no `app.py`.

**Quanto custa:** o plano grátis dá 250 buscas do SerpApi por mês. Cada pesquisa no Busca Peças gasta 1 busca para listar os anúncios e mais 1 para cada link direto (Mercado Livre e Shopee). Ou seja, até 3 por pesquisa, cerca de 80 pesquisas por mês no plano grátis.
- Para economizar, use `RESOLVER_LINK=0`. Assim cada pesquisa gasta só 1 busca (cerca de 250 por mês), mas o link abre a página do produto no Google Shopping, e não o anúncio direto.
- Se precisar de mais, o plano pago começa em US$ 25 por mês, com 1.000 buscas.

**Limitação:** só aparecem os anúncios do Mercado Livre e da Shopee que o Google Shopping mostra. Isso cobre a maioria dos produtos, mas peças muito específicas podem não aparecer. Nesse caso, o resultado vem como `encontrado: false` para aquela loja.

### Modo APIs oficiais (opcional)

Só é usado se `SERPAPI_KEY` estiver vazio.

**Mercado Livre** (gratuito)
1. Entre em https://developers.mercadolivre.com.br com a conta do Mercado Livre e crie uma aplicação.
2. Em "URI de redirect", coloque `https://SEU-DOMINIO/ml/callback`. Precisa ser https.
3. Copie o Client ID e o Client Secret.

**Shopee** (programa de afiliados)
1. Cadastre-se em https://affiliate.shopee.com.br. A aprovação é manual e pode levar alguns dias.
2. No painel, abra "Open API" e copie o App ID e o Secret.
3. Bônus: o resultado também traz o `link_afiliado`. Se você usar esse link, ganha comissão quando alguém comprar.

Os dois funcionam de forma independente. Se um ainda não estiver configurado, o serviço responde com o outro.

## 2. Rodar

```bash
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Ou com Docker:

```bash
docker build -t busca-pecas .
docker run -d -p 8000:8000 -v busca-pecas-dados:/data busca-pecas
```

No modo SerpApi o serviço já está pronto: abra `http://localhost:8000`. No modo de APIs oficiais, depois de rodar, **uma única vez**, abra `https://SEU-DOMINIO/ml/autorizar` e autorize com a conta do Mercado Livre. O serviço guarda o token e renova sozinho dali em diante.

Para conferir se está tudo configurado, abra `https://SEU-DOMINIO/saude`.

## 3. Usar

**Página:** `https://SEU-DOMINIO/`

**Só o link (o mais usado):**
```
GET /api/link?q=ventilador arno 40cm
→ https://produto.mercadolivre.com.br/MLB-...        (texto puro, só o link)

GET /api/link?q=hélice ventilador arno 40cm&loja=shopee
→ link do mais barato só na Shopee

GET /api/links?q=ventilador arno 40cm
→ {"mercadolivre": "https://...", "shopee": "https://..."}   (null se não achar)
```
- `/api/link` devolve o link do anúncio mais barato entre as duas lojas, ou de uma só, se você informar `loja`.
- Se não achar nada, responde com **status 404** e corpo vazio.
- O link é sempre do anúncio na própria loja, nunca a página do Google. Se o anúncio mais barato não tiver link direto, o serviço tenta o próximo mais barato.

Exemplo em Python:
```python
import requests
link = requests.get("http://localhost:8000/api/link", params={"q": "arruela secador mondial"}).text
```

**Resultado completo, com preço, título etc. (por GET):**
```
GET /api/buscar?q=hélice ventilador arno 40cm
GET /api/buscar?q=ventilador arno 40cm&excluir=hélice,grade,motor
GET /api/buscar?q=resistência secador mondial&marketplaces=shopee
```

**API, por POST (JSON):**
```bash
curl -X POST https://SEU-DOMINIO/api/buscar \
  -H "Content-Type: application/json" -H "X-API-Key: SUA_CHAVE" \
  -d '{"q": "arruela secador mondial SC-10", "excluir": ["kit"], "somente_novos": true}'
```

| Parâmetro | Padrão | O que faz |
|---|---|---|
| `q` | (obrigatório) | O que buscar |
| `marketplaces` | `mercadolivre,shopee` | Onde buscar |
| `excluir` | vazio | Palavras que descartam um anúncio (ex.: `capa,adesivo`) |
| `somente_novos` | `true` | Só produtos novos (Mercado Livre) |
| `estrito` | `true` | Exige todas as palavras da busca no título |

**Resposta:**
```json
{
  "busca": "hélice ventilador arno 40cm",
  "mais_barato": "shopee",
  "resultados": {
    "mercadolivre": {"encontrado": true, "preco": 35.5, "titulo": "Helice Ventilador ARNO 40 cm",
                     "link": "https://produto.mercadolivre.com.br/MLB-...", "frete_gratis": false, ...},
    "shopee":       {"encontrado": true, "preco": 31.9, "titulo": "Hélice ventilador Arno 40cm",
                     "link": "https://shopee.com.br/...", "link_afiliado": "https://s.shopee.com.br/...", ...}
  }
}
```

No modo SerpApi, cada resultado também traz `link_direto`. Se for `true`, o `link` abre o anúncio na própria loja. Se for `false`, abre a página do produto no Google Shopping.

Se `API_KEY` estiver definida, toda chamada precisa do cabeçalho `X-API-Key`. A página pede a chave uma vez e guarda no navegador.

Documentação interativa da API: `https://SEU-DOMINIO/docs`

## Limitações

- O preço é o do anúncio. **Frete não está incluído**, porque ele depende do CEP.
- Na Shopee, a busca cobre os produtos que participam do programa de afiliados, que são a grande maioria, mas não todos.
- Se o Mercado Livre responder 403, confira no DevCenter se a aplicação está ativa e com as permissões de leitura.
