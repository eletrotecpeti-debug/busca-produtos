"""
Busca Peças — serviço que procura um produto ou peça no Mercado Livre e na
Shopee e devolve o link do anúncio mais barato de cada marketplace.

Fonte dos dados:
  - com SERPAPI_KEY: Google Shopping via SerpApi (não precisa de conta no ML nem na Shopee)
  - sem SERPAPI_KEY: APIs oficiais (ML_CLIENT_ID/SECRET e SHOPEE_APP_ID/SECRET)

Rotas:
  GET  /                      página de busca
  GET  /api/link?q=...        só o link do anúncio mais barato (texto puro)
  GET  /api/links?q=...       só os links, um por loja (JSON)
  GET  /api/buscar?q=...      resultado completo (JSON)
  POST /api/buscar            API (JSON no corpo)
  GET  /ml/autorizar          liga sua conta do Mercado Livre (uma vez)
  GET  /ml/callback           retorno da autorização do Mercado Livre
  GET  /saude                 mostra quais marketplaces estão configurados
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse


def _carregar_env(arquivo: Path) -> None:
    """Lê o .env da pasta do projeto (sem sobrescrever variáveis já definidas)."""
    if arquivo.exists():
        for linha in arquivo.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                k, v = linha.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_carregar_env(Path(__file__).parent / ".env")
from telecontrol import telecontrol, limpar_texto  # noqa: E402  (depois do .env)
from pydantic import BaseModel, model_validator

# ---------------------------------------------------------------- config ----
BASE = Path(__file__).parent
TOKEN_FILE = Path(os.getenv("ML_TOKEN_FILE", BASE / "ml_token.json"))

ML_CLIENT_ID = os.getenv("ML_CLIENT_ID", "")
ML_CLIENT_SECRET = os.getenv("ML_CLIENT_SECRET", "")
ML_REDIRECT_URI = os.getenv("ML_REDIRECT_URI", "")
ML_SITE = os.getenv("ML_SITE", "MLB")  # MLB = Brasil

SHOPEE_APP_ID = os.getenv("SHOPEE_APP_ID", "")
SHOPEE_SECRET = os.getenv("SHOPEE_SECRET", "")
SHOPEE_URL = os.getenv("SHOPEE_URL", "https://open-api.affiliate.shopee.com.br/graphql")

SERPAPI_KEY = os.getenv("SERPAPI_KEY", "")  # nunca coloque a chave no código: use o .env ou as variáveis do Railway
RESOLVER_LINK = os.getenv("RESOLVER_LINK", "1") != "0"  # 0 = economiza buscas, devolve link do Google
TENTATIVAS = int(os.getenv("TENTATIVAS_LINK", "2"))  # quantos anúncios tentar por loja até achar o link direto

API_KEY = os.getenv("API_KEY", "")  # se definido, a API exige o cabeçalho X-API-Key
QUANTOS = int(os.getenv("RESULTADOS_ANALISADOS", "50"))
TIMEOUT = httpx.Timeout(20.0)

app = FastAPI(title="Busca Peças", version="1.0")


# ------------------------------------------------------------- filtros ----
def normalizar(txt: str) -> str:
    txt = unicodedata.normalize("NFKD", txt or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", txt.lower()).strip()


PALAVRAS_VAZIAS = {"de", "da", "do", "das", "dos", "para", "pra", "com", "e", "o", "a", "em", "p"}


UNIDADES = {"cm", "mm", "v", "w", "l", "uf", "mf", "a", "hz", "kg", "g", "ml", "pas", "p"}
# Modelo do aparelho: letras + número, com ou sem hífen (SC-12, NVT-40, B02, AF-01, L-89)
MODELO = re.compile(r"(?<![a-z0-9])([a-z]{1,5})-?(\d{1,4})(?![0-9])")  # sem espaço: "arno 40" não é modelo


def termos(q: str) -> list[str]:
    """O que precisa aparecer no título:
    - modelos (sc-12) como um código inteiro, guardados como '#sc#12';
    - números exatos ('40cm' vira '40');
    - palavras pelo começo (secador aceita secadora; 'sc' não casa com 'escova')."""
    # mantém o hífen para reconhecer o modelo (normalizar() troca '-' por espaço)
    n = re.sub(r"[^a-z0-9\- ]+", " ", unicodedata.normalize("NFKD", q).encode("ascii", "ignore").decode().lower())
    exigidos = []
    for letras, num in MODELO.findall(n):
        if letras not in UNIDADES:
            exigidos.append(f"#{letras}#{num}")
    sem_modelos = MODELO.sub(lambda m: " " if m.group(1) not in UNIDADES else m.group(0), n)
    t = normalizar(re.sub(r"(\d)([a-zA-Z])", r"\1 \2", sem_modelos))
    exigidos += [p for p in t.split() if p not in PALAVRAS_VAZIAS and p not in UNIDADES]
    return exigidos


def casa(titulo: str, exigidos: list[str]) -> bool:
    bruto = " " + normalizar(titulo) + " "
    tit = " " + normalizar(re.sub(r"(\d)([a-zA-Z])", r"\1 \2", titulo)) + " "
    for p in exigidos:
        if p.startswith("#"):
            _, letras, num = p.split("#")
            if not re.search(rf"(?<![a-z0-9]){letras}\s?{num}(?![0-9])", bruto):
                return False
        elif p.isdigit():
            if f" {p} " not in tit:  # número tem que ser exato (40 ≠ 140)
                return False
        elif not re.search(rf"(?<![a-z0-9]){re.escape(p)}", tit):
            return False
    return True


def excluido(titulo: str, excluir: list[str]) -> bool:
    tit = normalizar(titulo)
    return any(normalizar(e) and normalizar(e) in tit for e in excluir)


def niveis(q: str) -> list[list[str]]:
    """Do mais exigente ao mais solto, para nomes longos do cadastro
    ('MOTOR VF40 220V 3V 7525' raramente aparece inteiro num título):
    todas as palavras -> modelos + 3 primeiras palavras + 1º número -> modelos + 2 palavras."""
    t = termos(q)
    modelos = [x for x in t if x.startswith("#")]
    palavras = [x for x in t if not x.startswith("#") and not x.isdigit() and len(x) > 2]
    numeros = [x for x in t if x.isdigit()]
    tentativas = [t, modelos + palavras[:3] + numeros[:1], modelos + palavras[:2]]
    # nomes com dois códigos (AS-I471 ... VF40): basta um deles + marca + peça
    tentativas += [[m] + palavras[:2] for m in modelos]
    # último recurso: sem código de modelo (ex.: "MOD2" quase nunca está no título do anúncio)
    if len(palavras) >= 3:
        tentativas.append(palavras[:3])
    out = []
    for n in tentativas:
        if n and n not in out:
            out.append(n)
    return out


def filtrar(itens: list[dict], q: str, excluir: list[str], estrito: bool, relaxar: bool = False) -> list[dict]:
    validos = [i for i in itens if i["preco"] and i["preco"] > 0 and not excluido(i["titulo"], excluir)]
    if estrito:
        for exigidos in (niveis(q) if relaxar else [termos(q)]):
            achados = [i for i in validos if casa(i["titulo"], exigidos)]
            if achados:
                validos = achados
                break
        else:
            validos = []
    validos = sem_acessorio(validos, q)
    return sorted(validos, key=lambda i: i["preco"])


def sem_acessorio(itens: list[dict], q: str) -> list[dict]:
    """'MOTOR MALLORY TS40' não deve virar 'Capa do motor ... TS40': se a peça pedida só aparece
    depois de 'do/da/de/para' e há anúncios da própria peça, ficam só esses."""
    pal = [x for x in termos(q) if not x.startswith("#") and not x.isdigit() and len(x) > 2][:2]
    if not pal or not itens:
        return itens

    def acessorio(titulo: str) -> bool:
        tit = normalizar(titulo)
        return any(not tit.startswith(w) and re.search(rf"\b(do|da|de|dos|das|para|p)\s+{re.escape(w)}", tit)
                   for w in pal)

    proprios = [i for i in itens if not acessorio(i["titulo"])]
    return proprios or itens


def escolher(itens: list[dict], q: str, excluir: list[str], estrito: bool) -> tuple[Optional[dict], int]:
    validos = filtrar(itens, q, excluir, estrito)
    return (validos[0] if validos else None), len(validos)


# ------------------------------------------------------- Mercado Livre ----
_ml_lock = asyncio.Lock()


def _ml_ler() -> dict:
    try:
        return json.loads(TOKEN_FILE.read_text())
    except Exception:
        return {}


def _ml_salvar(dados: dict) -> None:
    dados["expira_em"] = time.time() + int(dados.get("expires_in", 21600)) - 300
    TOKEN_FILE.write_text(json.dumps(dados))


async def ml_token(cli: httpx.AsyncClient) -> str:
    async with _ml_lock:
        tok = _ml_ler()
        if tok.get("access_token") and tok.get("expira_em", 0) > time.time():
            return tok["access_token"]
        if not tok.get("refresh_token"):
            raise RuntimeError("Mercado Livre não autorizado: abra /ml/autorizar uma vez.")
        r = await cli.post(
            "https://api.mercadolibre.com/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": ML_CLIENT_ID,
                "client_secret": ML_CLIENT_SECRET,
                "refresh_token": tok["refresh_token"],
            },
            headers={"accept": "application/json"},
        )
        if r.status_code != 200:
            raise RuntimeError(f"Falha ao renovar token do Mercado Livre: {r.text[:200]}")
        _ml_salvar(r.json())  # o refresh_token muda a cada renovação
        return r.json()["access_token"]


async def buscar_ml(cli: httpx.AsyncClient, q: str, somente_novos: bool) -> list[dict]:
    token = await ml_token(cli)
    params = {"q": q, "sort": "price_asc", "limit": QUANTOS}
    if somente_novos:
        params["condition"] = "new"
    r = await cli.get(
        f"https://api.mercadolibre.com/sites/{ML_SITE}/search",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )
    if r.status_code == 403:
        raise RuntimeError("Mercado Livre recusou a busca (403). Confira as permissões da aplicação no DevCenter.")
    r.raise_for_status()
    itens = []
    for it in r.json().get("results", []):
        frete = (it.get("shipping") or {}).get("free_shipping")
        itens.append({
            "titulo": it.get("title", ""),
            "preco": float(it.get("price") or 0),
            "link": it.get("permalink"),
            "imagem": (it.get("thumbnail") or "").replace("http://", "https://"),
            "vendedor": (it.get("seller") or {}).get("nickname"),
            "condicao": {"new": "novo", "used": "usado"}.get(it.get("condition"), it.get("condition")),
            "frete_gratis": bool(frete),
        })
    return itens


# --------------------------------------------------------------- Shopee ----
SHOPEE_QUERY = """
query($kw: String, $limit: Int, $page: Int) {
  productOfferV2(keyword: $kw, sortType: 4, limit: $limit, page: $page) {
    nodes { itemId productName priceMin priceMax offerLink productLink
            imageUrl shopName ratingStar sales }
  }
}"""


def _shopee_auth(corpo: str) -> str:
    ts = str(int(time.time()))
    assinatura = hashlib.sha256(f"{SHOPEE_APP_ID}{ts}{corpo}{SHOPEE_SECRET}".encode()).hexdigest()
    return f"SHA256 Credential={SHOPEE_APP_ID}, Timestamp={ts}, Signature={assinatura}"


async def buscar_shopee(cli: httpx.AsyncClient, q: str) -> list[dict]:
    corpo = json.dumps({"query": SHOPEE_QUERY, "variables": {"kw": q, "limit": QUANTOS, "page": 1}},
                       separators=(",", ":"))
    r = await cli.post(SHOPEE_URL, content=corpo,
                       headers={"Content-Type": "application/json", "Authorization": _shopee_auth(corpo)})
    r.raise_for_status()
    dados = r.json()
    if dados.get("errors"):
        raise RuntimeError(f"Shopee: {dados['errors'][0].get('message', dados['errors'])}")
    itens = []
    for n in ((dados.get("data") or {}).get("productOfferV2") or {}).get("nodes", []):
        itens.append({
            "titulo": n.get("productName", ""),
            "preco": float(n.get("priceMin") or 0),
            "link": n.get("productLink") or n.get("offerLink"),
            "link_afiliado": n.get("offerLink"),
            "imagem": n.get("imageUrl"),
            "vendedor": n.get("shopName"),
            "avaliacao": n.get("ratingStar"),
            "vendidos": n.get("sales"),
        })
    return itens


# -------------------------------------------- SerpApi (Google Shopping) ----
SERPAPI_URL = "https://serpapi.com/search.json"
LOJAS = {"mercadolivre": ("mercado livre", "mercadolivre"), "shopee": ("shopee",)}


def _loja_de(nome: str) -> Optional[str]:
    n = normalizar(nome)
    for chave, apelidos in LOJAS.items():
        if any(a in n.replace(" ", "") or a in n for a in apelidos):
            return chave
    return None


async def _serp(cli: httpx.AsyncClient, params: dict) -> dict:
    r = await cli.get(SERPAPI_URL, params={**params, "api_key": SERPAPI_KEY})
    dados = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or dados.get("error"):
        raise RuntimeError(f"SerpApi: {dados.get('error') or r.text[:200]}")
    return dados


async def buscar_serpapi(cli: httpx.AsyncClient, q: str) -> dict[str, list[dict]]:
    """Uma busca no Google Shopping (Brasil), do mais barato ao mais caro,
    separada por marketplace."""
    dados = await _serp(cli, {"engine": "google_shopping", "q": q, "gl": "br", "hl": "pt-br",
                              "google_domain": "google.com.br", "location": "Brazil", "sort_by": 1})
    por_loja: dict[str, list[dict]] = {k: [] for k in LOJAS}
    for it in dados.get("shopping_results", []):
        loja = _loja_de(it.get("source", ""))
        if not loja:
            continue
        por_loja[loja].append({
            "titulo": it.get("title", ""),
            "preco": float(it.get("extracted_price") or 0),
            "link": it.get("product_link"),  # página do Google; trocado pelo link direto depois
            "imagem": it.get("thumbnail"),
            "vendedor": it.get("source"),
            "avaliacao": it.get("rating"),
            "_token": it.get("immersive_product_page_token"),
        })
    return por_loja


async def link_direto(cli: httpx.AsyncClient, item: dict, loja: str) -> dict:
    """Troca o link do Google pelo link do anúncio na própria loja (1 busca extra)."""
    tok = item.pop("_token", None)
    if not tok or not RESOLVER_LINK:
        item["link_direto"] = False
        return item
    try:
        dados = await _serp(cli, {"engine": "google_immersive_product", "page_token": tok,
                                  "more_stores": "true", "gl": "br", "hl": "pt-br"})
        lojas = [s for s in (dados.get("product_results") or {}).get("stores", [])
                 if _loja_de(s.get("name", "")) == loja and s.get("link")]
        if lojas:
            # Atenção: em "stores", o campo price/extracted_price pode ser o valor da PARCELA
            # (ex.: "R$ 2,69"); o preço real vem em total/extracted_total. Sem total, mantém o
            # preço da busca principal, que vem certo.
            def real(s):
                return float(s.get("extracted_total") or item["preco"])
            s = min(lojas, key=real)
            item["link"] = s["link"]
            item["preco"] = real(s)
            item["frete"] = s.get("shipping")
            item["link_direto"] = True
            return item
    except Exception:
        pass
    item["link_direto"] = False
    return item


# ------------------------------------------------------------------ API ----
class Pedido(BaseModel):
    q: str
    marketplaces: list[str] = ["mercadolivre", "shopee"]
    excluir: list[str] = []
    somente_novos: bool = True
    estrito: bool = True
    relaxar: bool = False


def ml_ok() -> bool:
    return bool(ML_CLIENT_ID and ML_CLIENT_SECRET)


def shopee_ok() -> bool:
    return bool(SHOPEE_APP_ID and SHOPEE_SECRET)


async def _um(nome: str, coro, q: str, excluir: list[str], estrito: bool) -> dict:
    try:
        itens = await coro
    except Exception as e:  # erro de um marketplace não derruba o outro
        return {"ok": False, "erro": str(e)}
    melhor, n = escolher(itens, q, excluir, estrito)
    if not melhor:
        return {"ok": True, "encontrado": False, "analisados": len(itens),
                "aviso": "Nenhum anúncio com todas as palavras da busca. Tente menos termos ou estrito=false."}
    return {"ok": True, "encontrado": True, "analisados": len(itens), "compativeis": n, **melhor}


async def executar_serpapi(p: Pedido, q: str) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as cli:
        try:
            por_loja = await buscar_serpapi(cli, q)
        except Exception as e:
            return {k: {"ok": False, "erro": str(e)} for k in p.marketplaces}
        async def por_marketplace(loja: str) -> dict:
            itens = por_loja.get(loja, [])
            validos = filtrar(itens, q, p.excluir, p.estrito, p.relaxar)
            base = {"ok": True, "analisados": len(itens), "compativeis": len(validos)}
            if not validos:
                return {**base, "encontrado": False,
                        "aviso": "Nenhum anúncio desta loja no Google Shopping com todas as palavras da busca."}
            if not RESOLVER_LINK:
                return {**base, "encontrado": True, **validos[0], "link_direto": False}
            # Tenta os mais baratos, em ordem, até achar um com link direto do anúncio.
            for item in validos[:TENTATIVAS]:
                item = await link_direto(cli, dict(item), loja)
                if item["link_direto"]:
                    return {**base, "encontrado": True, **item}
            return {**base, "encontrado": False,
                    "aviso": "Achei o produto, mas não consegui o link direto do anúncio."}

        lojas = list(p.marketplaces)
        res = await asyncio.gather(*[por_marketplace(lj) for lj in lojas])
    for r in res:
        r.pop("_token", None)
    return dict(zip(lojas, res))


async def executar(p: Pedido) -> dict:
    q = p.q.strip()
    if len(q) < 2:
        raise HTTPException(400, "Informe o que buscar em q.")
    if SERPAPI_KEY:
        resultado = await executar_serpapi(p, q)
        candidatos = [(k, v) for k, v in resultado.items() if v.get("encontrado")]
        mais_barato = min(candidatos, key=lambda kv: kv[1]["preco"])[0] if candidatos else None
        return {"busca": q, "fonte": "google_shopping", "mais_barato": mais_barato, "resultados": resultado}
    tarefas = {}
    async with httpx.AsyncClient(timeout=TIMEOUT) as cli:
        if "mercadolivre" in p.marketplaces:
            tarefas["mercadolivre"] = (_um("mercadolivre", buscar_ml(cli, q, p.somente_novos), q, p.excluir, p.estrito)
                                       if ml_ok() else None)
        if "shopee" in p.marketplaces:
            tarefas["shopee"] = (_um("shopee", buscar_shopee(cli, q), q, p.excluir, p.estrito)
                                 if shopee_ok() else None)
        nomes = list(tarefas)
        res = await asyncio.gather(*[t if t else asyncio.sleep(0, {"ok": False, "erro": "não configurado"})
                                     for t in tarefas.values()])
    resultado = dict(zip(nomes, res))
    candidatos = [(k, v) for k, v in resultado.items() if v.get("encontrado")]
    mais_barato = min(candidatos, key=lambda kv: kv[1]["preco"])[0] if candidatos else None
    return {"busca": q, "mais_barato": mais_barato, "resultados": resultado}


def checar_chave(chave: Optional[str]) -> None:
    if API_KEY and chave != API_KEY:
        raise HTTPException(401, "X-API-Key inválida ou ausente.")


@app.get("/api/buscar")
async def api_get(q: str = Query(..., description="ex.: arruela secador mondial SC-10"),
                  marketplaces: str = "mercadolivre,shopee",
                  excluir: str = "",
                  somente_novos: bool = True,
                  estrito: bool = True,
                  x_api_key: Optional[str] = Header(None)):
    checar_chave(x_api_key)
    return await executar(Pedido(q=q, marketplaces=[m.strip() for m in marketplaces.split(",") if m.strip()],
                                 excluir=[e.strip() for e in excluir.split(",") if e.strip()],
                                 somente_novos=somente_novos, estrito=estrito))


@app.post("/api/buscar")
async def api_post(p: Pedido, x_api_key: Optional[str] = Header(None)):
    checar_chave(x_api_key)
    return await executar(p)


def _so_links(resultado: dict) -> dict:
    """{'mercadolivre': 'https://...', 'shopee': 'https://...'} — só anúncios com link direto."""
    return {k: (v["link"] if v.get("encontrado") and v.get("link_direto", True) else None)
            for k, v in resultado["resultados"].items()}


async def consultar_telecontrol(q: str, marca: str) -> dict:
    if not telecontrol.configurado:
        return {"encontrado": False, "motivo": "Telecontrol não configurado."}
    try:
        return await telecontrol.buscar(q, marca or None)
    except Exception as e:  # falha no Telecontrol não impede a busca nos marketplaces
        return {"encontrado": False, "motivo": f"Erro no Telecontrol: {e}"}


@app.get("/api/peca", summary="Telecontrol primeiro; se não tiver, o anúncio mais barato no ML/Shopee")
async def api_peca(q: str, marca: str = Query("", description="opcional: mondial, ventisol, gama, ibbl, itatiaia..."),
                   detalhes: bool = Query(False, description="inclui os resultados de cada marketplace (usado pela página)"),
                   x_api_key: Optional[str] = Header(None)):
    checar_chave(x_api_key)
    tc = await consultar_telecontrol(q, marca)
    if tc.get("encontrado"):
        return {"fonte": "telecontrol", **{k: v for k, v in tc.items() if k != "encontrado"}}
    # Nome do cadastro ("MONDIAL 0947-77 - MOTOR ... [SC]"): sem códigos para os marketplaces,
    # com a marca no texto, e filtro que afrouxa se o nome for longo demais.
    q_mk = limpar_texto(q)
    if marca and normalizar(marca) not in normalizar(q_mk):
        q_mk = f"{marca} {q_mk}"
    r = await executar(Pedido(q=q_mk, relaxar=True))
    links = _so_links(r)
    validos = sorted((r["resultados"][k]["preco"], k, v) for k, v in links.items() if v)
    extra = {"resultados": r["resultados"]} if detalhes else {}
    if not validos:
        return JSONResponse({"fonte": None, "telecontrol": tc.get("motivo"), "catalogo": tc.get("catalogo"),
                             "mensagem": "Não encontrado no Telecontrol, no Mercado Livre nem na Shopee.", **extra}, 404)
    preco, loja, link = validos[0]
    return {"fonte": loja, "link": link, "preco": preco, "titulo": r["resultados"][loja].get("titulo"),
            "telecontrol": tc.get("motivo"), "catalogo": tc.get("catalogo"), **extra}


class PedidoPeca(BaseModel):
    texto: str
    marca: str = ""
    detalhes: bool = False


@app.post("/api/peca", summary="Mesmo que o GET, recebendo {\"texto\": \"...\"} em JSON")
async def api_peca_post(p: PedidoPeca, x_api_key: Optional[str] = Header(None)):
    return await api_peca(q=p.texto, marca=p.marca, detalhes=p.detalhes, x_api_key=x_api_key)


# ======================================================== GARANTIA (Telecontrol)
# Fluxo: o OS Control chama /preparar -> mostra a prévia ao atendente -> (ajustar) -> /confirmar grava no Telecontrol.
# Essas rotas exigem API_KEY configurada: elas abrem OS na fábrica.

class Flexivel(BaseModel):
    """O OS Control manda null quando falta um dado e números no lugar de texto (os_fabricante: 9990055)."""

    @model_validator(mode="before")
    @classmethod
    def _limpar(cls, v):
        if not isinstance(v, dict):
            return v
        campos = cls.model_fields
        saida = {}
        for k, x in v.items():
            if x is None:
                continue  # usa o padrão do campo
            if k in campos and campos[k].annotation is str and isinstance(x, (int, float)):
                x = str(int(x)) if isinstance(x, float) and x.is_integer() else str(x)
            saida[k] = x
        return saida


class Revenda(Flexivel):
    nome: str = ""
    cnpj: str = ""
    fone: str = ""
    email: str = ""


class ProdutoGarantia(Flexivel):
    referencia: str = ""     # código do produto NA FÁBRICA (ex.: ASS0178)
    modelo: str = ""         # modelo comercial (ex.: EOLIC TRAVEL)
    descricao: str = ""
    voltagem: str = ""       # "127" ou "220"
    serie: str = ""
    qtde: int = 1
    defeito: str = ""        # texto; só é escolhido se combinar com a lista da fábrica


class PedidoGarantia(Flexivel):
    marca: str               # como no OS Control: "GAMA ITALY", "MONDIAL"...
    os_fabricante: str
    data_abertura: str       # dd/mm/aaaa
    nota_fiscal: str = ""
    data_nf: str = ""        # dd/mm/aaaa
    revenda: Revenda = Revenda()
    obs: str = ""
    produto: ProdutoGarantia = ProdutoGarantia()
    nf_base64: str = ""      # foto/PDF da NF em base64 (preferível)
    nf_nome: str = ""
    nf_url: str = ""         # ou um endereço público da foto


class AjusteGarantia(Flexivel):
    buscar_produto: str = ""  # pesquisa outra vez pelo nome (ex.: "MYSTERE")
    produto_ref: str = ""
    defeito_valor: str = ""


GARANTIA_KEY = os.getenv("GARANTIA_KEY", "")  # chave só da garantia (as buscas de preço continuam sem chave)


def checar_chave_garantia(chave: Optional[str]) -> None:
    if not GARANTIA_KEY:
        raise HTTPException(403, "Configure GARANTIA_KEY no servidor para usar a garantia (ela abre OS na fábrica).")
    if chave != GARANTIA_KEY:
        raise HTTPException(401, "X-API-Key inválida ou ausente.")
    if not telecontrol.configurado:
        raise HTTPException(503, "Telecontrol não configurado.")


@app.post("/api/garantia/preparar", summary="Preenche o Cadastro OS Revenda no Telecontrol e devolve a prévia (não grava)")
async def garantia_preparar(p: PedidoGarantia, x_api_key: Optional[str] = Header(None)):
    checar_chave_garantia(x_api_key)
    try:
        return await telecontrol.preparar_garantia(p.model_dump())
    except RuntimeError as e:
        raise HTTPException(422, str(e))


@app.post("/api/garantia/{token}/ajustar", summary="Escolhe o produto e/ou o defeito na prévia")
async def garantia_ajustar(token: str, a: AjusteGarantia, x_api_key: Optional[str] = Header(None)):
    checar_chave_garantia(x_api_key)
    try:
        return await telecontrol.ajustar_garantia(token, a.produto_ref, a.defeito_valor, a.buscar_produto)
    except KeyError:
        raise HTTPException(404, "Prévia não encontrada ou expirada. Prepare de novo.")
    except RuntimeError as e:
        raise HTTPException(422, str(e))


@app.post("/api/garantia/{token}/confirmar", summary="O atendente confirmou: grava a OS no Telecontrol")
async def garantia_confirmar(token: str, x_api_key: Optional[str] = Header(None)):
    checar_chave_garantia(x_api_key)
    try:
        return await telecontrol.confirmar_garantia(token)
    except KeyError:
        raise HTTPException(404, "Prévia não encontrada ou expirada. Prepare de novo.")
    except RuntimeError as e:
        raise HTTPException(422, str(e))


@app.post("/api/garantia/{token}/explodir", summary="Depois do Gravar: clica em Explodir no Telecontrol")
async def garantia_explodir(token: str, x_api_key: Optional[str] = Header(None)):
    checar_chave_garantia(x_api_key)
    try:
        return await telecontrol.explodir_garantia(token)
    except KeyError:
        raise HTTPException(404, "Prévia não encontrada, expirada ou ainda não gravada.")
    except RuntimeError as e:
        raise HTTPException(422, str(e))


@app.post("/api/garantia/{token}/cancelar", summary="Descarta a prévia sem gravar")
async def garantia_cancelar(token: str, x_api_key: Optional[str] = Header(None)):
    checar_chave_garantia(x_api_key)
    return {"cancelado": await telecontrol.cancelar_garantia(token)}


@app.get("/api/link", response_class=PlainTextResponse,
         summary="Só o link do anúncio mais barato (texto puro)")
async def api_link(q: str, loja: str = Query("", description="mercadolivre, shopee ou vazio (o mais barato dos dois)"),
                   excluir: str = "", somente_novos: bool = True, estrito: bool = True,
                   telecontrol_primeiro: bool = Query(True, description="consulta o Telecontrol antes dos marketplaces"),
                   x_api_key: Optional[str] = Header(None)):
    checar_chave(x_api_key)
    if telecontrol_primeiro and not loja:
        tc = await consultar_telecontrol(q, "")
        if tc.get("encontrado"):
            preco = f"R$ {tc['preco']:.2f}".replace(".", ",") if tc.get("preco") is not None else "preço a confirmar"
            return f"TELECONTROL | {tc['marca'].upper()} | {tc['referencia']} | {tc['descricao']} | {preco}"
    lojas = [loja] if loja else ["mercadolivre", "shopee"]
    r = await executar(Pedido(q=q, marketplaces=lojas, excluir=[e.strip() for e in excluir.split(",") if e.strip()],
                              somente_novos=somente_novos, estrito=estrito))
    links = _so_links(r)
    validos = [(r["resultados"][k]["preco"], v) for k, v in links.items() if v]
    if not validos:
        return PlainTextResponse("", status_code=404)
    return min(validos)[1]


@app.get("/api/links", summary="Só os links do anúncio mais barato em cada loja (JSON)")
async def api_links(q: str, excluir: str = "", somente_novos: bool = True, estrito: bool = True,
                    x_api_key: Optional[str] = Header(None)):
    checar_chave(x_api_key)
    r = await executar(Pedido(q=q, excluir=[e.strip() for e in excluir.split(",") if e.strip()],
                              somente_novos=somente_novos, estrito=estrito))
    return _so_links(r)


@app.on_event("shutdown")
async def _fechar():
    await telecontrol.fechar()


@app.get("/saude")
async def saude():
    return {"telecontrol": telecontrol.configurado, "serpapi": bool(SERPAPI_KEY), "mercadolivre": ml_ok() and bool(_ml_ler().get("refresh_token")),
            "mercadolivre_credenciais": ml_ok(), "shopee": shopee_ok(), "exige_chave": bool(API_KEY)}


# ----------------------------------------------- autorização Mercado Livre --
@app.get("/ml/autorizar")
async def ml_autorizar():
    if not (ml_ok() and ML_REDIRECT_URI):
        raise HTTPException(500, "Defina ML_CLIENT_ID, ML_CLIENT_SECRET e ML_REDIRECT_URI.")
    return RedirectResponse(
        "https://auth.mercadolivre.com.br/authorization?response_type=code"
        f"&client_id={ML_CLIENT_ID}&redirect_uri={ML_REDIRECT_URI}")


@app.get("/ml/callback", response_class=HTMLResponse)
async def ml_callback(code: str):
    async with httpx.AsyncClient(timeout=TIMEOUT) as cli:
        r = await cli.post("https://api.mercadolibre.com/oauth/token", data={
            "grant_type": "authorization_code", "client_id": ML_CLIENT_ID,
            "client_secret": ML_CLIENT_SECRET, "code": code, "redirect_uri": ML_REDIRECT_URI,
        }, headers={"accept": "application/json"})
    if r.status_code != 200:
        raise HTTPException(400, f"Mercado Livre recusou a autorização: {r.text[:300]}")
    _ml_salvar(r.json())
    return "<h2>Mercado Livre conectado.</h2><p>Pode fechar esta aba e usar a busca.</p>"


@app.get("/")
async def pagina():
    return FileResponse(BASE / "static" / "index.html")
