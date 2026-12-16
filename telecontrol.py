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
        marca = marca or detectar_marca(q)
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
        if not a["peca"] and not a["modelos"]:
            return {"encontrado": False, "marca": marca, "motivo": "Informe qual peça procurar."}

        async with self._lock:
            await self._abrir()
            if not ESTADO.exists():
                await self._logar()
            await self._entrar_fabrica(marca)
            precificadas: dict[str, dict] = {}
            no_catalogo = []

            # 1) Pelo modelo do aparelho: lista todas as peças do produto e filtra pelo nome da peça.
            for modelo in a["modelos"][:2]:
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
        return {"encontrado": True, "marca": marca, **opcoes[0], "outras_opcoes": opcoes[1:6]}

    async def fechar(self):
        if self._browser:
            await self._browser.close()
            await self._pw.stop()


telecontrol = Telecontrol()
