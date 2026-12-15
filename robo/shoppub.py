"""Catálogo da Shoppub pela API v1 — fonte confiável de preço De/Por e estoque por tamanho.

Não sofre o bloqueio do Cloudflare do storefront (o scrape do site é instável): a API v1
responde com token. O token fica no env SHOPPUB_TOKEN (secret do GitHub), nunca no código.

catalogo(log) devolve os PRODUTOS (pais) já com De, Por, imagem, link e a grade de tamanhos
com estoque — no mesmo formato que o madrugada/gerar.py espera.
best_sellers(dias, log) devolve o ranking de gira do GA4 (via Windsor), por ID do site.
"""
import os
import re
import time
import json

import requests

BASE = "https://www.outlet360.com.br/api/v1"
UA = "robo-madrugada-outlet360"


def _headers():
    tok = os.environ.get("SHOPPUB_TOKEN")
    if not tok:
        raise SystemExit("❌ Falta o secret SHOPPUB_TOKEN no repositório.")
    return {"Authorization": f"Token {tok}", "Accept": "application/json", "User-Agent": UA}


def _get(url, log, **params):
    """GET com retry de throttle (429). url pode ser caminho relativo ou a URL completa do 'next'."""
    if not url.startswith("http"):
        url = f"{BASE}/{url.lstrip('/')}"
    for _ in range(8):
        r = requests.get(url, headers=_headers(), params=params or None, timeout=90)
        if r.status_code == 429:
            m = re.search(r"(\d+)\s*second", r.text or "")
            espera = min((int(m.group(1)) + 1) if m else 10, 65)
            log(f"   429 (throttle): esperando {espera}s")
            time.sleep(espera)
            continue
        r.raise_for_status()
        return r.json()
    raise SystemExit("❌ Shoppub: throttle persistente (429) ao ler o catálogo.")


def _rows(log):
    """Todas as páginas de /produtos/ (pais + variações de tamanho)."""
    data = _get("produtos/", log, page_size=250)
    # Descoberta: loga a estrutura real dos 2 primeiros registros uma única vez,
    # para confirmar os nomes dos campos (preço, estoque, atributos, imagens, pai/variação).
    if data.get("results"):
        log("🔎 AMOSTRA Shoppub (2 primeiros registros, campos reais da API):")
        log(json.dumps(data["results"][:2], ensure_ascii=False)[:3000])
    rows = []
    pagina = 0
    while True:
        rows += data.get("results", [])
        pagina += 1
        if pagina % 25 == 0:
            log(f"   ... {len(rows)} registros lidos")
        nxt = data.get("next")
        if not nxt:
            break
        data = _get(nxt, log)
    log(f"Shoppub: {len(rows)} registros lidos ({pagina} páginas)")
    return rows


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


CDN = "https://cdn.shoppub.io/cdn-cgi/image/w=1000,h=1000,q=80,f=auto/"


def _img_url(x):
    """Resolve uma imagem para URL do CDN. Aceita URL pronta, caminho (outlet360/media/...) ou dict."""
    if not x:
        return None
    if isinstance(x, dict):
        for k in ("foto_cdn", "url", "imagem", "image", "src", "link", "grande", "media", "arquivo", "file", "caminho", "path", "foto"):
            v = x.get(k)
            if v:
                return _img_url(v)
        return None
    if isinstance(x, (int, float)):
        return None  # só id numérico não dá pra montar a URL (precisa do hash do arquivo)
    s = str(x)
    if s.startswith("http"):
        return s
    if "/" in s:  # caminho tipo outlet360/media/uploads/produtos/foto/<hash>/file.jpeg
        return CDN + s.lstrip("/")
    return None


def _primeira_imagem(row):
    im = row.get("imagens") or row.get("imagem") or row.get("fotos") or row.get("imagens_info")
    if isinstance(im, list):
        for x in im:
            u = _img_url(x)
            if u:
                return u
        return None
    return _img_url(im)


def _tamanho(row, parent_sku=None):
    """Rótulo de tamanho da variação: 1º pelo sufixo do SKU (TOMH...-P -> P), senão pelos atributos."""
    sku = str(row.get("sku") or "")
    if parent_sku and sku.upper().startswith(str(parent_sku).upper()) and len(sku) > len(parent_sku):
        suf = sku[len(parent_sku):].lstrip("-_. ").upper()
        if suf:
            return suf
    if "-" in sku:
        suf = sku.rsplit("-", 1)[-1].strip().upper()
        if suf and suf != sku.upper():
            return suf
    ats = row.get("atributos") or row.get("atributos_info") or []
    if isinstance(ats, dict):
        ats = list(ats.values())
    for a in ats:
        if not isinstance(a, dict):
            continue
        nome = str(a.get("nome") or a.get("atributo") or a.get("chave") or a.get("key") or "").lower()
        if any(k in nome for k in ("tamanho", "grade", "size", "numera", "manequim")):
            val = a.get("valor") or a.get("value") or a.get("opcao") or a.get("opção")
            if val:
                return str(val).strip().upper()
    return None


def _ativo(row):
    v = row.get("ativo")
    return v is None or v in (True, 1, "true", "True", "1", "sim", "S")


def catalogo(log=print):
    """Produtos (pais) com De, Por, imagem, link, grade e estoque por tamanho."""
    rows = _rows(log)
    base = BASE.rsplit("/api/", 1)[0]  # https://www.outlet360.com.br

    pais, filhos = {}, []
    for r in rows:
        parent = r.get("parent") or r.get("parent_sku") or r.get("produto_pai") or r.get("pai")
        if parent:
            filhos.append((parent, r))
        else:
            if r.get("id") is not None:
                pais[str(r["id"])] = r
            if r.get("sku"):
                pais[str(r["sku"])] = r

    # agrupa variações por pai
    grupos = {}
    for parent, f in filhos:
        grupos.setdefault(str(parent), []).append(f)

    # descoberta única: 1 pai COM variações (imagens cruas) + 1 variação crua, para conferir os campos
    for pai0 in pais.values():
        v0 = grupos.get(str(pai0.get("id")), []) or grupos.get(str(pai0.get("sku")), [])
        if v0:
            log("🔎 PAI com variações — imagens=" + json.dumps(pai0.get("imagens"), ensure_ascii=False)[:500])
            log("🔎 VARIAÇÃO crua — " + json.dumps(
                {k: v0[0].get(k) for k in ("sku", "parent", "parent_sku", "preco_de", "preco_por", "estoque", "atributos")},
                ensure_ascii=False)[:500])
            break

    prods = []
    sem_pai = 0
    for chave, pai in list(pais.items()):
        # evita processar o mesmo pai duas vezes (indexado por id e por sku)
        if pai.get("_visto"):
            continue
        pai["_visto"] = True
        vars_ = grupos.get(str(pai.get("id")), []) or grupos.get(str(pai.get("sku")), [])
        fonte_preco = vars_ or [pai]
        psku = pai.get("sku")

        des = [d for d in (_num(v.get("preco_de")) for v in fonte_preco) if d]
        pors = [p for p in (_num(v.get("preco_por") or v.get("preco")) for v in fonte_preco) if p]
        de = max(des) if des else _num(pai.get("preco_de"))
        por = min(pors) if pors else _num(pai.get("preco_por") or pai.get("preco"))

        tamanhos, disponiveis = [], []
        for v in vars_:
            t = _tamanho(v, psku)
            if not t:
                continue
            tamanhos.append(t)
            est = _num(v.get("estoque"))
            if est and est > 0:
                disponiveis.append(t)
        if not vars_:  # produto sem variação (tamanho único)
            est = _num(pai.get("estoque"))
            if est and est > 0:
                tamanhos = disponiveis = ["U"]

        slug = pai.get("slug") or (pai.get("link") or "").rstrip("/").split("/")[-1]
        if not slug:
            sem_pai += 1
            continue
        link = pai.get("link") or f"{base}/produto/{slug}"
        if link.startswith("/"):
            link = base + link

        prods.append({
            "id": pai.get("id"),
            "sku": pai.get("sku"),
            "slug": slug,
            "link": link,
            "nome": (pai.get("nome") or slug).strip(),
            "imagem": _primeira_imagem(pai),
            "de": de,
            "por": por,
            "tamanhos": tamanhos,
            "disponiveis": disponiveis,
            "ativo": _ativo(pai),
            "rank": 9999,
        })

    ativos = [p for p in prods if p["ativo"]]
    log(f"Shoppub: {len(prods)} produtos (pais) · {len(ativos)} ativos · {len(filhos)} variações")
    return ativos


def best_sellers(dias, log):
    """Gira por produto (ID do site) no GA4, via Windsor. {item_id(str): quantidade}."""
    chave = os.environ.get("WINDSOR_API_KEY")
    if not chave:
        log("⚠️ Sem WINDSOR_API_KEY: seleção vai só por maior desconto (sem ranking de gira).")
        return {}
    try:
        r = requests.get("https://connectors.windsor.ai/googleanalytics4", timeout=180, params={
            "api_key": chave, "date_preset": f"last_{dias}d",
            "fields": "item_id,item_name,items_purchased"})
        r.raise_for_status()
    except Exception as e:  # noqa
        log(f"⚠️ GA4 (Windsor) indisponível ({e}): seleção só por maior desconto.")
        return {}
    total = {}
    for row in r.json().get("data", []):
        k = str(row.get("item_id") or "").strip()
        if k:
            total[k] = total.get(k, 0) + float(row.get("items_purchased") or 0)
    log(f"GA4 (Windsor): {len(total)} produtos com venda nos últimos {dias} dias")
    return total
