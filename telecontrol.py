"""
Consulta de peças no Telecontrol (posvenda.telecontrol.com.br), como posto autorizado.

Como o portal funciona (mapeado em 16/12/2026):
  - Depois do login aparece o "Login Único" com as fábricas atendidas.
    Trocar de fábrica = abrir  /assist/login_unico.php?id=<ID>  (a sessão passa a ser daquela fábrica;
    a Esmaltec redireciona para esmaltec.telecontrol.com.br).
  - Catálogo de peças (busca livre):  /assist/peca_pesquisa.php?campo=<TEXTO>&tipo=descricao|referencia
      -> tabela [referência, descrição]. Procura o TEXTO como um trecho contínuo
         ("HELICE 40" acha "HELICE 40 AZ", mas não "HELICE 6 PAS 40CM").
  - Catálogo de produtos:  /assist/produto_pesquisa_2_nv.php?descricao=<TEXTO>
  - Preço:  /assist/tabela_precos.php  (GET; campos do form frm_tabela)
      referencia_peca=<REF>     -> linhas [ref, descrição, un, preço, ipi] (agrupadas por produto)
      referencia_produto=<REF>  -> todas as peças daquele produto, com preço
      "Peça Não Encontrada"     -> a peça existe no catálogo mas não está à venda na tabela
  - Algumas fábricas não liberam preço ("TABELA DE PREÇOS BLOQUEADA") e a Makita usa outra tela.

Tudo roda num Chromium sem janela (Playwright), com uma única sessão; as buscas são feitas
uma de cada vez porque trocar de fábrica muda a sessão inteira.
"""
from __future__ import annotations

import asyncio
import os
import re
import unicodedata
from pathlib import Path
from typing import Optional

BASE_URL = os.getenv("TELECONTROL_URL", "https://posvenda.telecontrol.com.br")
LOGIN = os.getenv("TELECONTROL_LOGIN", "")
SENHA = os.getenv("TELECONTROL_SENHA", "")
ESTADO = Path(os.getenv("TELECONTROL_SESSAO", Path(__file__).parent / "telecontrol_sessao.json"))
MAX_PRECOS = int(os.getenv("TELECONTROL_MAX_PRECOS", "8"))  # quantas peças consultar preço por busca

# id da fábrica no Login Único -> (nome, situação da tabela de preços)
FABRICAS = {
    "mondial":    (151, "ok"),
    "ventisol":   (139, "ok"),        # muitas peças do catálogo sem preço ("Peça Não Encontrada")
    "gama":       (164, "ok"),
    "ibbl":       (90,  "ok"),
    "itatiaia":   (183, "ok"),
    "esmaltec":   (30,  "ok"),        # quase todas sem preço na tabela atual
    "multilaser": (230, "bloqueada"),
    "cadence":    (35,  "bloqueada"),
    "oster":      (35,  "bloqueada"),
    "makita":     (42,  "tela_propria"),
    "mq":         (186, "desconhecida"),
}
# Fábricas cuja tabela usa um valor simbólico igual para todas as peças (conferido em 16/12/2026:
# Ventisol TAB-FATURAMENTO = R$ 1,99 em 100% das peças com preço). A peça existe e pode ser pedida,
# mas esse valor não é o preço real.
PRECO_SIMBOLICO = {"ventisol": 1.99}

APELIDOS = {"gama italy": "gama", "agratto": "ventisol", "grupo multilaser": "multilaser",
            "mq professional": "mq", "aiwa": "mondial", "xzone": "mondial", "x-zone": "mondial"}

# Abreviações usadas nos nomes das peças (principalmente Mondial).
SINONIMOS = {
    "motor": ["MOTOR", "MT "], "grade": ["GRADE", "GRD"], "chave": ["CHAVE", "CHA ", "CHV"],
    "cabo": ["CABO", "CB "], "carcaca": ["CARCACA", "CP "], "alca": ["ALCA"],
    "helice": ["HELICE"], "resistencia": ["RESISTENCIA", "RES ", "EL AQUEC", "ELEM AQUEC", "ELEMENTO AQUEC"],
    "botao": ["BOTAO"], "valvula": ["VALVULA", "VALV"], "temporizador": ["TEMPOR", "TIMER"],
    "timer": ["TEMPOR", "TIMER"], "suporte": ["SUPORTE", "SUP "], "base": ["BASE"], "fusivel": ["FUS "],
    "termico": ["FUS TERMI", "TERM "], "batedor": ["BATEDOR"], "tigela": ["TIGELA"], "cesto": ["CESTO", "CESTA"],
    "tampa": ["TAMPA", "TP "], "copo": ["COPO"], "jarra": ["JARRA"], "faca": ["FACA"],
    "lamina": ["LAMINA"], "capacitor": ["CAPACITOR"], "termostato": ["TERMOSTATO", "TERM ", "CONTR TEMP"],
    "arruela": ["ARRUELA"], "pe": ["PE "], "embalagem": ["EMB"], "manual": ["MAN"],
}
# Palavras que descrevem o aparelho, não a peça (não entram no filtro do nome da peça).
APARELHOS = {"ventilador", "secador", "cabelo", "liquidificador", "batedeira", "fritadeira", "airfryer", "air", "fryer", "forno", "sanduicheira", "grill", "panela", "eletrica", "chaleira", "torradeira", "mixer", "processador", "espremedor",
             "fogao", "geladeira", "bebedouro", "purificador", "prancha", "chapinha", "escova", "cafeteira",
             "aspirador", "furadeira", "parafusadeira", "mesa", "coluna", "parede", "teto", "de", "da", "do",
             "para", "p", "com", "peca", "pecas", "original"}

JS = r"""
async ([acao, a]) => {
  const dec = async (u) => new TextDecoder('windows-1252').decode(await (await fetch(u)).arrayBuffer());
  const doc = (h) => new DOMParser().parseFromString(h, 'text/html');
  const linhas = (h) => { let g = ''; const o = [];
    doc(h).querySelectorAll('tr').forEach(tr => {
      const c = [...tr.cells].map(x => x.innerText.trim().replace(/\s+/g, ' '));
      if (c.length === 1 && c[0]) g = c[0];
      else if (c.length > 1 && !/^(Refer|Código|Par[âa]m)/.test(c[0])) o.push({grupo: g, c});
    }); return o; };
  if (acao === 'pecas') {
    const h = await dec('peca_pesquisa.php?' + new URLSearchParams({campo: a.texto, tipo: a.tipo || 'descricao', exibir_inativas: ''}));
    return linhas(h).filter(l => l.c.length >= 2).map(l => ({ref: l.c[0], desc: l.c[1]}));
  }
  if (acao === 'produtos') {
    const h = await dec('produto_pesquisa_2_nv.php?' + new URLSearchParams({descricao: a.texto, exibe: '', linha_produto: '', posicao: '', referencia: '', linhas_vonder: ''}));
    return linhas(h).map(l => l.c.filter(x => x && !x.includes(':'))).filter(c => c.length >= 2 && /\d/.test(c[0]))
                    .map(c => ({ref: c[0], nome: c[1]}));
  }
  if (acao === 'precos') {
    const f = document.forms.frm_tabela;
    if (!f) return {bloqueada: /BLOQUEAD/i.test(document.body.innerText), itens: []};
    const base = {}; [...f.elements].forEach(e => { if (e.name && e.type !== 'button') base[e.name] = e.value; });
    const h = await dec('tabela_precos.php?' + new URLSearchParams({...base, ...a}));
    const itens = linhas(h).filter(l => l.c.length >= 4 && /^\d[\d.]*,\d{2}$/.test(l.c[3]))
                           .map(l => ({produto: l.grupo, ref: l.c[0], desc: l.c[1], un: l.c[2], preco: l.c[3]}));
    return {bloqueada: false, itens};
  }
}
"""


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9\-/ ]+", " ", t)).strip().upper()


def _preco(txt: str) -> float:
    return float(txt.replace(".", "").replace(",", "."))


def detectar_marca(q: str) -> Optional[str]:
    n = " " + _norm(q).lower() + " "
    for apelido, marca in APELIDOS.items():
        if f" {apelido} " in n:
            return marca
    for marca in FABRICAS:
        if f" {marca} " in n:
            return marca
    return None


def analisar(q: str, marca: Optional[str]) -> dict:
    """Separa a busca em: modelos (NV-41, SC-10, HD5), números (40, 127) e palavras da peça."""
    palavras = _norm(q).lower().split()
    tirar = {marca} | set(APELIDOS) | set(FABRICAS)
    modelos, numeros, peca = [], [], []
    for p in palavras:
        p2 = re.sub(r"(\d+)(cm|mm|v|w|l)$", r"\1", p)
        if p in tirar:
            continue
        if re.search(r"[a-z]", p) and re.search(r"\d", p) and p2 == p:   # NV-41, SC10, HD5
            modelos.append(p.upper())
        elif p2.isdigit():
            numeros.append(p2)
        elif p not in APARELHOS:
            peca.append(p)
    return {"modelos": modelos, "numeros": numeros, "peca": peca}


def _casa(desc: str, a: dict) -> bool:
    d = " " + _norm(desc) + " "
    dsp = d.replace(" ", "")
    for p in a["peca"]:
        ok = False
        for bruto in SINONIMOS.get(p, [p.upper()]):
            alt = _norm(bruto)
            # abreviação (MT, CB, "TERM ") tem que ser palavra inteira; palavra longa aceita plural
            inteira = len(alt) <= 3 or bruto.endswith(" ")
            padrao = rf"(?<![A-Z]){re.escape(alt)}(?![A-Z])" if inteira else rf"(?<![A-Z]){re.escape(alt)}"
            if re.search(padrao, d):
                ok = True
                break
        if not ok:
            return False
    for n in a["numeros"]:
        if not re.search(rf"(?<!\d){n}(?!\d)", d):
            return False
    for m in a["modelos"]:
        if m.replace("-", "") not in dsp.replace("-", ""):
            return False
    return True


def normalizar_marca(marca: Optional[str]) -> Optional[str]:
    """Aceita a marca como o OS Control manda ('GAMA ITALY', 'MQ PROFESSIONAL', 'Ventisol'...)."""
    if not marca:
        return None
    n = _norm(marca).lower()
    if n in FABRICAS:
        return n
    if n in APELIDOS:
        return APELIDOS[n]
    for m in FABRICAS:                     # 'gama italy' -> 'gama', 'mq professional' -> 'mq'
        if n.split()[0] == m:
            return m
    return n  # marca fora do Telecontrol (ex.: 'arno'): continua valendo para o motivo


# Códigos de peça que aparecem nos nomes do cadastro do OS Control
# Mondial 0947-77 / C0064-21 · Gama MPABR0000002993 · Ventisol SC5105 / NE405 · numéricos (IBBL, Itatiaia, Cadence)
_REF = [
    re.compile(r"(?<![A-Z0-9])C?(\d{4}-\d{2,3})(?![0-9])"),
    re.compile(r"(?<![A-Z0-9])(MPABR\d{10})(?![0-9])"),
    re.compile(r"(?<![A-Z0-9])((?:SC|NE)\d{3,6})(?![0-9])"),
    re.compile(r"(?<![A-Z0-9\-])(\d{6,11})(?![0-9\-])"),
]


def extrair_referencias(q: str) -> list[str]:
    t = unicodedata.normalize("NFKD", q or "").encode("ascii", "ignore").decode().upper()
    refs = []
    for rx in _REF:
        for m in rx.findall(t):
            if m not in refs:
                refs.append(m)
    return refs


def limpar_texto(q: str) -> str:
    """Tira do nome do cadastro o que atrapalha a busca por texto: códigos, 'CJT', '[SC]', ' - '."""
    t = unicodedata.normalize("NFKD", q or "").encode("ascii", "ignore").decode()
    t = re.sub(r"\[[^\]]*\]?", " ", t)
    for rx in _REF:
        t = rx.sub(" ", t.upper())
    t = re.sub(r"\b(CJT|CONJ|COMPL|ORIGINAL|BRA)\b", " ", t)
    t = re.sub(r"(?<![A-Z0-9])-(?![A-Z0-9])", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class Telecontrol:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._pw = self._browser = self._ctx = self._page = None
        self._marca_atual = None

    @property
    def configurado(self) -> bool:
        return bool(LOGIN and SENHA)

    async def _abrir(self):
        if self._page:
            return
        from playwright.async_api import async_playwright
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=True)
        self._ctx = await self._browser.new_context(
            storage_state=str(ESTADO) if ESTADO.exists() else None, locale="pt-BR")
        self._page = await self._ctx.new_page()

    async def _logar(self):
        p = self._page
        await p.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        if "login_unico" in p.url or "menu_inicial" in p.url:
            return
        await p.locator("input[type=text], input[type=email]").first.fill(LOGIN)
        await p.locator("input[type=password]").first.fill(SENHA)
        await p.get_by_role("button", name=re.compile("Acessar", re.I)).click()
        await p.wait_for_load_state("domcontentloaded")
        await p.wait_for_timeout(1500)
        if "login" in p.url and "login_unico" not in p.url:
            raise RuntimeError("Telecontrol recusou o login. Confira TELECONTROL_LOGIN e TELECONTROL_SENHA.")
        await self._ctx.storage_state(path=str(ESTADO))
        self._marca_atual = None

    async def _entrar_fabrica(self, marca: str):
        p = self._page
        if self._marca_atual == marca and "tabela_precos" in p.url:
            return
        for tentativa in (1, 2):
            await p.goto(f"{BASE_URL}/assist/login_unico.php?id={FABRICAS[marca][0]}", wait_until="domcontentloaded")
            if "login_posvenda" in p.url or "externos/login" in p.url:
                await self._logar()            # sessão expirou
                continue
            origem = re.match(r"https?://[^/]+", p.url).group(0)   # Esmaltec muda de subdomínio
            pagina = "tabela_precos_makita.php" if marca == "makita" else "tabela_precos.php"
            await p.goto(f"{origem}/assist/{pagina}", wait_until="domcontentloaded")
            self._marca_atual = marca
            return
        raise RuntimeError("Não consegui abrir a fábrica no Telecontrol.")

    async def _js(self, acao: str, args: dict):
        return await self._page.evaluate(JS, [acao, args])

    async def buscar(self, q: str, marca: Optional[str] = None) -> dict:
        """Procura a peça na fábrica certa. Devolve as opções com preço, da mais barata para a mais cara."""
        marca = normalizar_marca(marca) or detectar_marca(q)
        refs = extrair_referencias(q)
        q = limpar_texto(q)
        if not marca:
            return {"encontrado": False, "motivo": "Marca não informada ou não atendida no Telecontrol."}
        if marca not in FABRICAS:
            return {"encontrado": False, "motivo": f"{marca} não está entre as fábricas do Telecontrol."}
        situacao = FABRICAS[marca][1]
        if situacao in ("bloqueada", "tela_propria"):
            return {"encontrado": False, "marca": marca,
                    "motivo": "Tabela de preços bloqueada para o posto." if situacao == "bloqueada"
                    else "Fábrica com tela de preços própria (ainda não integrada)."}
        a = analisar(q, marca)
        if not a["peca"] and not a["modelos"] and not refs:
            return {"encontrado": False, "marca": marca, "motivo": "Informe qual peça procurar."}

        async with self._lock:
            await self._abrir()
            if not ESTADO.exists():
                await self._logar()
            await self._entrar_fabrica(marca)
            precificadas: dict[str, dict] = {}
            no_catalogo = []

            # 0) Pelo código da peça (como vem do cadastro: "0947-77 - MOTOR ..."): consulta direta.
            for ref in refs[:3]:
                r = await self._js("precos", {"referencia_peca": ref})
                if r["bloqueada"]:
                    return {"encontrado": False, "marca": marca, "motivo": "Tabela de preços bloqueada."}
                for it in r["itens"]:
                    if _norm(it["ref"]) == _norm(ref):
                        precificadas.setdefault(it["ref"], it)
                        break
                if not r["itens"]:
                    no_catalogo.append({"ref": ref, "desc": "(código consultado; sem preço na tabela)"})
            if precificadas:
                a = {**a, "modelos": [], "peca": []}   # achou pelo código: não filtra mais por nome
            # 1) Pelo modelo do aparelho: lista todas as peças do produto e filtra pelo nome da peça.
            for modelo in (a["modelos"][:2] if not precificadas else []):
                produtos = await self._js("produtos", {"texto": modelo})
                for prod in produtos[:3]:
                    r = await self._js("precos", {"referencia_produto": prod["ref"]})
                    if r["bloqueada"]:
                        return {"encontrado": False, "marca": marca, "motivo": "Tabela de preços bloqueada."}
                    for it in r["itens"]:
                        if _casa(it["desc"], {**a, "modelos": []}):
                            precificadas.setdefault(it["ref"], it)
                if precificadas:
                    break

            # 2) Pelo nome da peça no catálogo (trecho contínuo), depois o preço de cada uma.
            if not precificadas and a["peca"]:
                tentativas = []
                principal = a["peca"][0].upper()
                if a["numeros"]:
                    tentativas.append(f"{principal} {a['numeros'][0]}")
                tentativas += [principal] + [s.strip() for s in SINONIMOS.get(a["peca"][0], [])[1:]]
                vistos = set()
                for t in tentativas:
                    for pc in await self._js("pecas", {"texto": t}):
                        if pc["ref"] not in vistos and _casa(pc["desc"], a):
                            vistos.add(pc["ref"])
                            no_catalogo.append(pc)
                    if no_catalogo:
                        break
                for pc in no_catalogo[:MAX_PRECOS]:
                    r = await self._js("precos", {"referencia_peca": pc["ref"]})
                    if r["bloqueada"]:
                        break
                    if r["itens"]:
                        precificadas.setdefault(pc["ref"], r["itens"][0])

        if not precificadas:
            motivo = ("A peça está no catálogo, mas sem preço na tabela do posto." if no_catalogo
                      else "Peça não encontrada no catálogo do Telecontrol.")
            return {"encontrado": False, "marca": marca, "motivo": motivo,
                    "catalogo": [f"{p['ref']} {p['desc']}" for p in no_catalogo[:5]]}
        opcoes = [{"referencia": it["ref"], "descricao": it["desc"], "preco": _preco(it["preco"]),
                   "unidade": it["un"], "produto": it["produto"]} for it in precificadas.values()]
        # "HELICE ..." vem antes de "BOTAO DA HELICE ...": a peça buscada é a principal do nome
        if a["peca"]:
            inicio = [_norm(alt) for alt in SINONIMOS.get(a["peca"][0], [a["peca"][0].upper()])]
            principais = [o for o in opcoes if any(_norm(o["descricao"]).startswith(i) for i in inicio)]
            if principais:
                opcoes = sorted(principais, key=lambda x: x["preco"]) + \
                    sorted([o for o in opcoes if o not in principais], key=lambda x: x["preco"])
            else:
                opcoes.sort(key=lambda x: x["preco"])
        else:
            opcoes.sort(key=lambda x: x["preco"])
        res = {"encontrado": True, "marca": marca, **opcoes[0], "outras_opcoes": opcoes[1:6]}
        simb = PRECO_SIMBOLICO.get(marca)
        if simb is not None and abs(res["preco"] - simb) < 0.001:
            res["preco_tabela"] = res["preco"]
            res["preco"] = None
            res["aviso"] = (f"A tabela da {marca.title()} no Telecontrol usa R$ {simb:.2f} para todas as peças "
                            "(valor simbólico). A peça existe; confirme o preço real ao fazer o pedido.").replace(".", ",", 1)
            for o in res["outras_opcoes"]:
                if abs(o["preco"] - simb) < 0.001:
                    o["preco"] = None
        return res

    # ======================================================= GARANTIA (OS Revenda)
    # Preenche o "Cadastro OS Revenda" numa aba guardada no servidor e devolve uma prévia.
    # Só grava no Telecontrol quando o OS Control chamar confirmar() (o atendente clicou em Confirmar).

    async def _foto(self, pg) -> str:
        import base64
        return base64.b64encode(await pg.screenshot(full_page=True, type="jpeg", quality=60)).decode()

    async def _estado_garantia(self, g: dict) -> dict:
        pg = g["pagina"]
        estado = await pg.evaluate(JS_GARANTIA_LER)
        return {"token": g["token"], "marca": g["marca"], "os_fabricante": g["dados"].get("os_fabricante"),
                "expira_em": g["expira"], **estado,
                "produto_opcoes": g.get("produto_opcoes", []), "produto_total": g.get("produto_total", 0),
                "produto_busca": g.get("produto_busca"), "anexo": g.get("anexo"),
                "pronto_para_confirmar": bool(estado["campos"].get("produto_referencia_0")
                                              and estado["campos"].get("produto_descricao_0")
                                              and (estado.get("defeito_escolhido") or not estado.get("tem_campo_defeito"))),
                "imagem_jpeg_base64": await self._foto(pg)}

    async def preparar_garantia(self, dados: dict) -> dict:
        import secrets
        import time as _t
        marca = normalizar_marca(dados.get("marca"))
        if marca not in FABRICAS:
            raise RuntimeError(f"Marca '{dados.get('marca')}' não está entre as fábricas do Telecontrol.")
        self._garantias = getattr(self, "_garantias", {})
        # limpa prévias velhas (20 min)
        for tk, g in list(self._garantias.items()):
            if g["expira"] < _t.time():
                await g["pagina"].close()
                self._garantias.pop(tk, None)

        async with self._lock:
            await self._abrir()
            if not ESTADO.exists():
                await self._logar()
            await self._entrar_fabrica(marca)
            origem = re.match(r"https?://[^/]+", self._page.url).group(0)
            pg = await self._ctx.new_page()
            await pg.goto(f"{origem}/assist/os_revenda.php", wait_until="domcontentloaded")
            if "os_revenda" not in pg.url:
                await pg.close()
                raise RuntimeError("Não consegui abrir o Cadastro OS Revenda no Telecontrol.")
            try:
                sem_permissao = "sem permiss" in _norm(await pg.inner_text("body", timeout=5000)).lower()
            except Exception:
                sem_permissao = False
            if sem_permissao:
                await pg.close()
                raise RuntimeError(f"A conta do posto na {marca.upper()} não tem permissão no Cadastro de OS de Revenda "
                                   "do Telecontrol (\"Sem permissão de acesso\"). Peça a liberação à fábrica.")
            await self._responder_marca_do_produto(pg, dados.get("marca") or marca)
            token = secrets.token_urlsafe(16)
            g = {"token": token, "marca": marca, "pagina": pg, "dados": dados, "expira": _t.time() + 20 * 60}
            self._garantias[token] = g

            p = dados.get("produto") or {}
            r = dados.get("revenda") or {}
            await pg.evaluate(JS_GARANTIA_PREENCHER, {
                "sua_os": dados.get("os_fabricante"), "data_abertura": dados.get("data_abertura"),
                "nota_fiscal": dados.get("nota_fiscal"), "data_nf": dados.get("data_nf"),
                "revenda_nome": r.get("nome"), "revenda_cnpj": r.get("cnpj"), "revenda_fone": r.get("fone"),
                "revenda_email": r.get("email"), "obs": dados.get("obs"),
                "produto_serie_0": p.get("serie"), "aux_nota_fiscal_0": dados.get("nota_fiscal"),
                "aux_qtde_0": p.get("qtde") or 1})

            # Produto: mesma pesquisa da lupa do portal; escolhe só se houver um único candidato
            await self._buscar_produtos(g, p)
            if len(g["produto_opcoes"]) == 1:
                await self._escolher_produto(g, g["produto_opcoes"][0]["ref"])

            # Nota fiscal
            g["anexo"] = await self._anexar_nf(pg, dados)
            return await self._estado_garantia(g)

    async def _buscar_produtos(self, g: dict, p: dict, texto: str = ""):
        """Tenta a referência, depois o modelo/descrição, tirando a marca e palavras vazias até achar algo."""
        pg, marca = g["pagina"], g["marca"]
        vazias = {"DE", "DA", "DO", "DAS", "DOS", "E", "PARA", "COM", "CABELO"} | {
            w.upper() for w in [marca] + [a for a, m in APELIDOS.items() if m == marca] for w in w.split()}
        vazias |= set(_norm(g["dados"].get("marca") or "").upper().split())
        tentativas = []
        if texto:
            tentativas.append(("referencia", texto))  # o atendente pode digitar o código (ASS0306)
        elif p.get("referencia"):
            tentativas.append(("referencia", p["referencia"]))
        for frase in ([texto] if texto else [p.get("modelo"), p.get("descricao")]):
            if not frase:
                continue
            tentativas.append(("descricao", frase))
            palavras = [w for w in _norm(frase).upper().split() if w not in vazias and len(w) > 1]
            for n in range(len(palavras), 0, -1):
                tentativas.append(("descricao", " ".join(palavras[:n])))
        g.pop("produto_sugerido", None)
        # o portal não acha "SC-12" (só "SC 12"): tenta também sem hífen
        tentativas = [x for tp, tr in tentativas
                      for x in ([(tp, tr)] + ([(tp, str(tr).replace("-", " "))] if tp == "descricao" and "-" in str(tr) else []))]
        # códigos de modelo (SC-12, 3300, 220V) para filtrar quando a pesquisa cair numa palavra genérica
        compacto = lambda s: re.sub(r"[^A-Z0-9]", "", _norm(s))
        modelos = [compacto(w) for frase in ([texto] if texto else [p.get("modelo"), p.get("descricao")]) if frase
                   for w in _norm(frase).split() if re.search(r"\d", w)]
        opcoes, vistos = [], set()
        for tipo, termo in tentativas:
            termo = str(termo).strip()
            if len(termo) < 3 or (tipo, termo) in vistos:
                continue
            vistos.add((tipo, termo))
            opcoes = await pg.evaluate(JS_GARANTIA_PRODUTOS, {"tipo": tipo, "valor": termo, "fab": FABRICAS[marca][0]})
            if p.get("referencia"):
                exato = [o for o in opcoes if _norm(o["ref"]) == _norm(p["referencia"])]
                opcoes = exato or opcoes
            if p.get("voltagem") and len(opcoes) > 1:
                v = [o for o in opcoes if p["voltagem"] in (o["volt"] + o["desc"])]
                opcoes = v or opcoes
            if modelos and len(opcoes) > 1:
                com_modelo = [o for o in opcoes if all(m in compacto(o["desc"] + o["volt"]) for m in modelos)]
                if not com_modelo:  # ex.: voltagem não bate; exige só os códigos com letra e número
                    fortes = [m for m in modelos if re.search(r"[A-Z]", m) and not re.fullmatch(r"\d+V", m)]
                    com_modelo = [o for o in opcoes if fortes and all(m in compacto(o["desc"]) for m in fortes)]
                opcoes = com_modelo or opcoes
            if texto and len(opcoes) > 1:
                # a pesquisa do portal só aceita um trecho; aqui filtramos por todas as palavras digitadas
                palavras = [w for w in _norm(texto).split() if w not in vazias and len(w) > 1]
                todas = [o for o in opcoes if all(w in _norm(o["desc"] + " " + o["volt"] + " " + o["ref"]) for w in palavras)]
                opcoes = todas or opcoes
                if len(opcoes) > 1:
                    # entre "MYSTERE 3300 220V" e "MYSTERE 3300 ION 220V", fica o que não tem palavra a mais
                    extra = lambda o: len(set(_norm(o["desc"]).split()) - set(palavras))
                    menor = min(extra(o) for o in opcoes)
                    melhores = [o for o in opcoes if extra(o) == menor]
                    if len(melhores) == 1:
                        opcoes = melhores + [o for o in opcoes if o is not melhores[0]]
                        g["produto_sugerido"] = melhores[0]["ref"]
            if opcoes:
                g["produto_busca"] = termo
                break
        if not opcoes:
            g["produto_busca"] = None
        g["produto_total"] = len(opcoes)
        g["produto_opcoes"] = opcoes[:60]

    async def _escolher_produto(self, g: dict, ref: str):
        pg = g["pagina"]
        op = next((o for o in g.get("produto_opcoes", []) if o["ref"] == ref), None)
        if not op:
            raise RuntimeError("Produto não está entre as opções da pesquisa.")
        try:
            await pg.evaluate("a => window.retorna_produto(...a)", op["args"])
        except Exception as e:
            raise RuntimeError(f"O portal não aceitou o produto {ref} ({str(e).splitlines()[0][:160]}).")
        # confere se o portal preencheu mesmo o produto (antes, uma escolha que não pegava passava calada)
        preenchido = ""
        for _ in range(6):
            preenchido = await pg.evaluate(
                "() => (document.querySelector('[name=produto_referencia_0]') || {}).value || ''")
            if preenchido:
                break
            await pg.wait_for_timeout(300)
        if not preenchido:
            raise RuntimeError(f"O portal não preencheu o produto {ref}. Escolha outro da lista ou pesquise pelo código.")
        # a lista de defeitos chega depois (por ajax): espera até ~8 s em vez de 1,5 s fixo,
        # senão ela vinha vazia em algumas fábricas (ex.: IBBL)
        for _ in range(16):
            await pg.wait_for_timeout(500)
            if await pg.evaluate(JS_GARANTIA_TEM_DEFEITOS) is not False:
                break
        # a lista da fábrica não tem "Selecione": o navegador marcaria o 1º defeito (ex.: BICO DERRETIDO) sozinho
        await pg.evaluate(JS_GARANTIA_DEFEITO_LIMPAR)
        defeito = (g["dados"].get("produto") or {}).get("defeito")
        if defeito:
            await pg.evaluate(JS_GARANTIA_DEFEITO, {"texto": _norm(defeito)})

    async def _responder_marca_do_produto(self, pg, marca: str):
        """Algumas fábricas (Grupo MK: Mondial, X-Zone, Aiwa) abrem a tela com uma janela
        "Qual a marca do produto?" que bloqueia o formulário até ser respondida."""
        for _ in range(6):
            for fr in pg.frames:
                try:
                    r = await fr.evaluate(JS_GARANTIA_MARCA_MODAL, {"marca": _norm(marca or "").upper()})
                except Exception:
                    continue
                if r:
                    await pg.wait_for_timeout(1500)
                    return r
            await pg.wait_for_timeout(500)
        return None

    async def _enviar_anexo(self, pg, nome: str) -> str:
        """O uploader do portal só põe o arquivo na fila: falta escolher o tipo do anexo e
        clicar em Upload. Só diz "NF anexada" quando o arquivo aparece na lista de enviados."""
        await pg.wait_for_timeout(800)
        enviado = False
        for fr in pg.frames:
            try:
                r = await fr.evaluate(JS_GARANTIA_ANEXO_ENVIAR)
            except Exception:
                continue
            if r:
                for _ in range(20):
                    await pg.wait_for_timeout(500)
                    try:
                        if await fr.evaluate(JS_GARANTIA_ANEXO_ENVIADO, {"nome": nome}):
                            enviado = True
                            break
                    except Exception:
                        break
                break
        # fecha a janela do uploader, que cobre o formulário (Esc primeiro; depois o "×" da janela)
        try:
            await pg.keyboard.press("Escape")
        except Exception:
            pass
        await pg.wait_for_timeout(400)
        for fr in pg.frames:
            try:
                await fr.evaluate(JS_GARANTIA_ANEXO_FECHAR)
            except Exception:
                pass
        # o uploader abre como um quadro (iframe) por cima do formulário: esconde o quadro
        # (e o fundo escuro) na página de fora — só visual, o arquivo já foi enviado ao portal
        for fr in pg.frames:
            if fr is pg.main_frame:
                continue
            try:
                if not await fr.evaluate("() => /Clique ou Arraste um arquivo|Nome do arquivo/i.test(document.body ? document.body.innerText : '')"):
                    continue
                el = await fr.frame_element()
                await el.evaluate(JS_GARANTIA_ANEXO_ESCONDER_QUADRO)
            except Exception:
                pass
        await pg.wait_for_timeout(500)
        return "NF anexada" if enviado else "NF escolhida, mas o portal não confirmou o envio — confira o anexo no portal"

    async def _anexar_nf(self, pg, dados: dict) -> str:
        """Anexa a foto/PDF da NF. Nunca trava a prévia: cada passo tem tempo-limite e,
        se não der, devolve o motivo (o atendente anexa à mão no portal)."""
        import base64
        conteudo, nome = None, dados.get("nf_nome") or f"nota-fiscal-{dados.get('os_fabricante', 'os')}.jpg"
        if dados.get("nf_base64"):
            conteudo = base64.b64decode(dados["nf_base64"].split(",")[-1])
        elif dados.get("nf_url"):
            import httpx
            async with httpx.AsyncClient(timeout=30) as cli:
                resp = await cli.get(dados["nf_url"])
                if resp.status_code == 200:
                    conteudo = resp.content
        if not conteudo:
            return "sem foto da NF"
        if conteudo[:4] == b"%PDF":
            tipo = "application/pdf"
        elif conteudo[:8] == b"\x89PNG\r\n\x1a\n":
            tipo = "image/png"
        elif conteudo[:4] == b"RIFF" and conteudo[8:12] == b"WEBP":
            tipo = "image/webp"
        else:
            tipo = "image/jpeg"
        arquivo = {"name": nome, "mimeType": tipo, "buffer": conteudo}

        async def entrada_de_arquivo():
            for fr in pg.frames:
                try:
                    entrada = fr.locator("input[type=file]")
                    if await entrada.count():
                        return entrada.first
                except Exception:
                    continue
            return None

        try:
            botao = pg.locator(".btn-call-fileuploader").first
            # Antes o click() esperava até 30 s por um botão escondido (ex.: Mondial) e a
            # prévia inteira caía por tempo esgotado no proxy do OS Control.
            if await botao.count() and await botao.is_visible():
                try:
                    await botao.click(timeout=5000)
                except Exception:
                    pass
                for _ in range(20):
                    await pg.wait_for_timeout(300)
                    entrada = await entrada_de_arquivo()
                    if entrada:
                        await entrada.set_input_files(arquivo, timeout=10000)
                        return await self._enviar_anexo(pg, nome)
            # Sem o botão do plugin (ex.: Esmaltec) ou ele não abriu: usa o campo de arquivo da própria página.
            entrada = await entrada_de_arquivo()
            if entrada:
                await entrada.set_input_files(arquivo, timeout=10000)
                return await self._enviar_anexo(pg, nome)
            return "campo de anexo não encontrado — anexe a NF no portal"
        except Exception as e:
            return f"não consegui anexar a NF ({type(e).__name__}) — anexe no portal"

    async def ajustar_garantia(self, token: str, produto_ref: str = "", defeito_valor: str = "",
                               buscar_produto: str = "") -> dict:
        g = getattr(self, "_garantias", {}).get(token)
        if not g:
            raise KeyError(token)
        async with self._lock:
            if buscar_produto:
                await self._buscar_produtos(g, {}, buscar_produto)
                if not produto_ref and len(g["produto_opcoes"]) == 1:
                    produto_ref = g["produto_opcoes"][0]["ref"]
                elif not produto_ref and g.pop("produto_sugerido", None):
                    produto_ref = g["produto_opcoes"][0]["ref"]
            if produto_ref:
                await self._escolher_produto(g, produto_ref)
                # só tenta de novo se nada foi enviado antes (evita anexar a NF duas vezes)
                if str(g.get("anexo", "")).startswith(("campo de anexo", "não consegui")) and (
                        g["dados"].get("nf_base64") or g["dados"].get("nf_url")):
                    g["anexo"] = await self._anexar_nf(g["pagina"], g["dados"])
            if defeito_valor:
                await g["pagina"].evaluate(JS_GARANTIA_DEFEITO, {"valor": defeito_valor})
            return await self._estado_garantia(g)

    async def confirmar_garantia(self, token: str) -> dict:
        """O atendente confirmou no OS Control: clica em Gravar no Telecontrol."""
        g = getattr(self, "_garantias", {}).get(token)
        if not g:
            raise KeyError(token)
        async with self._lock:
            # a sessão do portal é uma só: garante que ela está na fábrica desta garantia antes de gravar
            self._marca_atual = None
            await self._entrar_fabrica(g["marca"])
            pg = g["pagina"]
            antes = pg.url
            gravar = pg.locator("img[alt*='Gravar' i], button:has-text('Gravar'), input[value*='Gravar' i]").first
            if not await gravar.count():
                raise RuntimeError("Botão Gravar não encontrado.")
            avisos = []
            pg.once("dialog", lambda d: (avisos.append(d.message), asyncio.ensure_future(d.accept())))
            async with pg.expect_navigation(wait_until="domcontentloaded", timeout=60000):
                try:
                    await gravar.click(timeout=5000)
                except Exception:
                    # alguma janela do portal (ex.: o uploader da NF) ficou por cima do botão
                    await gravar.evaluate("el => el.click()")
            await pg.wait_for_timeout(1500)
            texto = await pg.evaluate("() => document.body.innerText.slice(0, 3000)")
            botoes = await pg.evaluate("""() => [...document.querySelectorAll('button,input[type=button],input[type=submit],img[alt],a')]
                .map(b => (b.innerText || b.value || b.alt || '').trim()).filter(t => /explodir|confirmar|finalizar/i.test(t)).slice(0, 5)""")
            resultado = {"token": token, "gravado": True, "endereco_antes": antes.split("?")[0],
                         "endereco_depois": pg.url.split("?")[0], "avisos_do_portal": avisos,
                         "texto_da_pagina": texto, "proximo_passo": botoes,
                         "imagem_jpeg_base64": await self._foto(pg)}
            g["confirmado"] = True
            return resultado

    async def explodir_garantia(self, token: str) -> dict:
        """Depois do Gravar, o portal pede 'Explodir' para validar a OS de revenda."""
        g = getattr(self, "_garantias", {}).get(token)
        if not g or not g.get("confirmado"):
            raise KeyError(token)
        async with self._lock:
            self._marca_atual = None
            await self._entrar_fabrica(g["marca"])
            pg = g["pagina"]
            alvo = pg.locator("button:has-text('Explodir'), input[value*='Explodir' i], img[alt*='Explodir' i], a:has-text('Explodir')").first
            if not await alvo.count():
                raise RuntimeError("Botão Explodir não encontrado na página do Telecontrol.")
            avisos = []
            pg.once("dialog", lambda d: (avisos.append(d.message), asyncio.ensure_future(d.accept())))
            try:
                async with pg.expect_navigation(wait_until="domcontentloaded", timeout=60000):
                    await alvo.click()
            except Exception:
                await pg.wait_for_timeout(3000)  # alguns portais explodem sem trocar de página
            texto = await pg.evaluate("() => document.body.innerText.slice(0, 3000)")
            return {"token": token, "explodido": True, "avisos_do_portal": avisos, "texto_da_pagina": texto,
                    "imagem_jpeg_base64": await self._foto(pg)}

    async def cancelar_garantia(self, token: str) -> bool:
        g = getattr(self, "_garantias", {}).pop(token, None)
        if g:
            await g["pagina"].close()
        return bool(g)

    async def fechar(self):
        if self._browser:
            await self._browser.close()
            await self._pw.stop()


# --- scripts que rodam dentro da página de OS Revenda do Telecontrol ---------------------------
JS_GARANTIA_PREENCHER = r"""
(valores) => {
  for (const [nome, v] of Object.entries(valores)) {
    const el = document.getElementsByName(nome)[0];
    if (!el || v === undefined || v === null || v === '') continue;
    el.value = String(v);
    for (const t of ['input', 'keyup', 'change', 'blur']) el.dispatchEvent(new Event(t, { bubbles: true }));
  }
}
"""

JS_GARANTIA_PRODUTOS = r"""
async ({ tipo, valor, fab }) => {
  const q = new URLSearchParams({ [tipo]: valor, posicao: '0', marca: '', login_fab_posto: String(fab || '') });
  const h = await (await fetch('pesquisa_produto_nv.php?' + q)).text();
  // lista: <tr onclick="...retorna_produto(...)">; resultado único: o portal devolve só o script retorna_produto(...)
  const vistos = new Set(), saida = [];
  // lê os argumentos respeitando aspas: nomes como "(LANCAMENTO) CAFETEIRA ..." têm parênteses dentro
  const chamadas = [];
  for (let i = h.indexOf('retorna_produto('); i >= 0; i = h.indexOf('retorna_produto(', i + 1)) {
    let j = i + 'retorna_produto('.length, aspas = null, dentro = '';
    for (; j < h.length; j++) {
      const c = h[j];
      if (aspas) { if (c === '\\') { dentro += c + h[++j]; continue; } if (c === aspas) aspas = null; }
      else if (c === "'" || c === '"') aspas = c;
      else if (c === ')') break;
      dentro += c;
    }
    chamadas.push(dentro);
  }
  for (const m of chamadas.map(x => [null, x])) {
    const args = (m[1].match(/'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|[^,\s]+/g) || []).map(a => a.replace(/^['"]|['"]$/g, '').replace(/\\(.)/g, '$1'));
    if (args.length < 3 || !args[1] || vistos.has(args[1])) continue;
    vistos.add(args[1]);
    saida.push({ ref: args[1], desc: args[2], volt: args[4] || '', args });
  }
  return saida;
}
"""

JS_GARANTIA_DEFEITO = r"""
({ texto, valor }) => {
  const s = document.getElementsByName('defeito_constatado_0')[0];
  if (!s) return false;
  const n = x => String(x || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase().replace(/\s+/g, ' ').trim();
  const op = valor ? [...s.options].find(o => o.value === valor)
                   : [...s.options].find(o => o.value && (n(o.text).includes(texto) || texto.includes(n(o.text))));
  if (!op) return false;
  s.value = op.value;
  s.dispatchEvent(new Event('change', { bubbles: true }));
  return true;
}
"""

JS_GARANTIA_ANEXO_ENVIAR = r"""
() => {
  const visivel = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const txt = el => String(el.value || el.textContent || '').trim();
  let mexeu = false;
  for (const s of document.querySelectorAll('select')) {
    if (!visivel(s) || !/tipo do anexo/i.test([...s.options].map(o => o.text).join(' '))) continue;
    const ops = [...s.options].filter(o => o.value);
    const op = ops.find(o => /nota\s*fiscal|\bnf\b/i.test(o.text)) || ops[0];
    if (op) { s.value = op.value; s.dispatchEvent(new Event('change', { bubbles: true })); mexeu = true; }
  }
  const botoes = [...document.querySelectorAll('button, a, input[type=button], input[type=submit]')].filter(visivel);
  const up = botoes.find(b => /^upload$/i.test(txt(b))) || botoes.find(b => /enviar todos/i.test(txt(b)));
  if (up) { up.click(); return true; }
  return mexeu;
}
"""

JS_GARANTIA_ANEXO_ENVIADO = r"""
({ nome }) => {
  // a lista de enviados é a tabela com "Nome do arquivo" / "Data do Envio"
  for (const t of document.querySelectorAll('table')) {
    if (!/data do envio/i.test(t.textContent || '')) continue;
    const linhas = [...t.querySelectorAll('tr')].filter(tr => !/nome do arquivo/i.test(tr.textContent || ''));
    if (linhas.some(tr => (tr.textContent || '').includes(nome) || /\d{2}\/\d{2}\/\d{4}/.test(tr.textContent || ''))) return true;
  }
  return false;
}
"""

JS_GARANTIA_ANEXO_FECHAR = r"""
() => {
  // 1) botões de fechar conhecidos; 2) um "×" pequeno fora da lista de arquivos;
  // 3) se a janela do uploader continuar na tela, esconde ela e o fundo escuro
  //    (só visual: o arquivo já foi enviado ao portal e o formulário fica intacto).
  const visivel = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  // a janela = o bloco flutuante (fixed/absolute) mais externo em volta do texto "Clique ou Arraste"
  const caixa = () => {
    const alvos = [...document.querySelectorAll('div, section')].filter(el => visivel(el) && /Clique ou Arraste um arquivo/i.test(el.textContent || ''));
    let f = null;
    for (let e = alvos[alvos.length - 1]; e && e !== document.body; e = e.parentElement)
      if (['fixed', 'absolute'].includes(getComputedStyle(e).position)) f = e;
    return f;
  };
  const seletores = '[data-dismiss=modal], [data-bs-dismiss=modal], .close, .btn-close, .modal-close, '
    + '.fancybox-close, .fancybox-close-small, .featherlight-close, .ui-dialog-titlebar-close, .mfp-close, .swal2-close';
  for (const el of [...document.querySelectorAll(seletores)].filter(visivel)) {
    if (el.closest('table')) continue;
    el.click(); if (!caixa()) return 'fechado';
  }
  for (const el of [...document.querySelectorAll('a, button, span, div, i')].filter(visivel)) {
    if (el.closest('table') || el.children.length || el.offsetWidth > 60) continue;
    if (/^[×✕✖xX]$/.test(String(el.textContent || '').trim())) { el.click(); if (!caixa()) return 'fechado'; }
  }
  const c = caixa();
  if (!c) return 'fechado';
  if (c.querySelector('input[name^=produto], input[name=nota_fiscal]')) return 'não escondi (o formulário está junto)';
  c.style.display = 'none';
  for (const el of [...document.body.querySelectorAll('div')].filter(visivel)) {
    const st = getComputedStyle(el), r = el.getBoundingClientRect();
    if (st.position === 'fixed' && r.width >= innerWidth * 0.9 && r.height >= innerHeight * 0.9 && !el.querySelector('form, input[name^=produto]'))
      el.style.display = 'none';
  }
  return 'escondido';
}
"""

JS_GARANTIA_ANEXO_ESCONDER_QUADRO = r"""
(quadro) => {
  // sobe do iframe até o bloco flutuante mais externo (fixed/absolute) e esconde; depois os fundos de tela cheia
  let alvo = quadro;
  for (let e = quadro.parentElement; e && e !== document.body; e = e.parentElement)
    if (['fixed', 'absolute'].includes(getComputedStyle(e).position) && !e.querySelector('input[name^=produto], input[name=nota_fiscal]')) alvo = e;
  alvo.style.display = 'none';
  for (const el of document.body.querySelectorAll('div')) {
    const st = getComputedStyle(el), r = el.getBoundingClientRect();
    if (st.position === 'fixed' && st.display !== 'none' && r.width >= innerWidth * 0.9 && r.height >= innerHeight * 0.9
        && !el.querySelector('input[name^=produto], input[name=nota_fiscal]'))
      el.style.display = 'none';
  }
  return true;
}
"""

JS_GARANTIA_MARCA_MODAL = r"""
({ marca }) => {
  const n = x => String(x || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  const visivel = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const alvo = n(marca);
  for (const s of document.querySelectorAll('select')) {
    if (!visivel(s) || /defeito|qtde|linha/i.test(s.name || '')) continue;
    const ops = [...s.options].filter(o => o.value);
    // só a lista de marcas (ex.: MONDIAL / X-ZONE / AIWA), nunca outro select da tela
    if (!ops.some(o => (alvo && n(o.text).includes(alvo)) || /MONDIAL|XZONE|AIWA/.test(n(o.text)))) continue;
    let caixa = s.parentElement;
    for (let i = 0; caixa && i < 5 && !/marca do produto/i.test(caixa.textContent || ''); i++) caixa = caixa.parentElement;
    if (!caixa) continue;
    const op = ops.find(o => alvo && (n(o.text).includes(alvo) || alvo.includes(n(o.text)))) || ops[0];
    if (!op) return null;
    s.value = op.value;
    s.dispatchEvent(new Event('change', { bubbles: true }));
    const botoes = [...caixa.querySelectorAll('button, input[type=button], input[type=submit], a')];
    const ok = botoes.find(b => /^\s*ok\s*$/i.test(b.value || b.textContent || ''));
    if (ok) ok.click();
    return op.text.trim();
  }
  return null;
}
"""

JS_GARANTIA_TEM_DEFEITOS = r"""
() => {
  const s = document.getElementsByName('defeito_constatado_0')[0];
  if (!s) return null;  // tela sem campo de defeito (ex.: Mondial): nada a esperar
  return [...s.options].some(o => o.value);
}
"""

JS_GARANTIA_DEFEITO_LIMPAR = r"""
() => {
  const s = document.getElementsByName('defeito_constatado_0')[0];
  if (!s) return false;
  if (![...s.options].some(o => o.value === '')) s.insertBefore(new Option('-- escolha o defeito --', ''), s.firstChild);
  s.value = '';
  return true;
}
"""

JS_GARANTIA_LER = r"""
() => {
  const nomes = ['sua_os','data_abertura','nota_fiscal','data_nf','revenda_nome','revenda_cnpj','revenda_fone',
                 'revenda_email','obs','produto_serie_0','produto_referencia_0','produto_descricao_0','voltagem_0',
                 'aux_nota_fiscal_0','aux_qtde_0'];
  const campos = {};
  for (const n of nomes) { const el = document.getElementsByName(n)[0]; if (el) campos[n] = el.value; }
  const s = document.getElementsByName('defeito_constatado_0')[0];
  const defeitos = s ? [...s.options].filter(o => o.value).map(o => ({ valor: o.value, texto: o.text.trim() })) : [];
  const escolhido = s && s.value ? { valor: s.value, texto: s.selectedOptions[0].text.trim() } : null;
  return { campos, defeito_opcoes: defeitos, defeito_escolhido: escolhido, tem_campo_defeito: !!s };
}
"""

telecontrol = Telecontrol()
