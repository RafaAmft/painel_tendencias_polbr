"""Coletor autoral de sinais imediatos: Google Trends Brasil (RSS + trendspyg opcional) e X/Twitter Brasil (trends24)."""
from __future__ import annotations

import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from .comum import PASTA_COLETA, agora_utc, gravar_json, http_texto, iso_utc, limpar_espacos

TRENDS_RSS_URL = "https://trends.google.com/trending/rss?geo=BR"
TRENDS24_BR_URL = "https://trends24.in/brazil/"
NS_HT = {"ht": "https://trends.google.com/trending/rss"}

_RE_LISTA_T24 = re.compile(r"<ol[^>]*class=[^>]*trend-card__list[^>]*>([\s\S]*?)</ol>", re.I)
_RE_ITEM_T24 = re.compile(
    r"<li[^>]*>[\s\S]*?<a[^>]*class=[^>]*trend-link[^>]*>([^<]+)</a>"
    r"(?:[\s\S]*?<span[^>]*class=[^>]*tweet-count[^>]*data-count=['\"]?(\d*)['\"]?[^>]*>([^<]*)</span>)?[\s\S]*?</li>",
    re.I,
)


def _coletar_google_trends() -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = []
    vistos: set[str] = set()

    # 1. Feed RSS oficial do Google Trends BR (traz tráfego aproximado + manchetes associadas)
    try:
        xml_txt = http_texto(TRENDS_RSS_URL, timeout=15.0, tentativas=2)
        raiz = ET.fromstring(xml_txt)
        for idx, item in enumerate(raiz.findall("./channel/item"), start=1):
            termo = limpar_espacos(item.findtext("title") or "", 120)
            if not termo or termo.lower() in vistos:
                continue
            vistos.add(termo.lower())
            trafego = limpar_espacos(item.findtext("ht:approx_traffic", default="", namespaces=NS_HT), 30)
            noticias_rel: list[str] = []
            url_principal = ""
            veiculo_principal = ""
            for n in item.findall("ht:news_item", namespaces=NS_HT):
                nt = limpar_espacos(n.findtext("ht:news_item_title", default="", namespaces=NS_HT), 160)
                nu = (n.findtext("ht:news_item_url", default="", namespaces=NS_HT) or "").strip()
                ns = limpar_espacos(n.findtext("ht:news_item_source", default="", namespaces=NS_HT), 50)
                if nt:
                    noticias_rel.append(nt)
                if not url_principal and nu.startswith("http"):
                    url_principal = nu
                    veiculo_principal = ns
            if not url_principal:
                q = urllib.parse.quote_plus(termo)
                url_principal = f"https://trends.google.com/trends/explore?geo=BR&q={q}"

            itens.append({
                "fonte": "Google Trends",
                "posicao": idx,
                "termo": termo,
                "volume": trafego or "em alta",
                "contexto": noticias_rel[:3],
                "manchete": noticias_rel[0] if noticias_rel else "",
                "veiculo": veiculo_principal,
                "url": url_principal,
            })
    except Exception as exc:  # noqa: BLE001
        print(f"[sinais] aviso Google Trends RSS: {exc}")

    # 2. Enriquecimento opcional via trendspyg se instalado no ambiente
    try:
        from trendspyg import download_google_trends_rss  # type: ignore

        extras = download_google_trends_rss(geo="BR") or []
        for row in extras:
            if not isinstance(row, dict):
                continue
            termo = limpar_espacos(str(row.get("trend") or row.get("title") or ""), 120)
            if not termo or termo.lower() in vistos:
                continue
            vistos.add(termo.lower())
            q = urllib.parse.quote_plus(termo)
            itens.append({
                "fonte": "Google Trends",
                "posicao": len(itens) + 1,
                "termo": termo,
                "volume": str(row.get("traffic") or "em alta"),
                "contexto": [],
                "manchete": "",
                "veiculo": "",
                "url": f"https://trends.google.com/trends/explore?geo=BR&q={q}",
            })
    except Exception:  # noqa: BLE001
        pass

    return itens[:30]


def _coletar_x_trends24() -> list[dict[str, Any]]:
    try:
        pagina = http_texto(TRENDS24_BR_URL, timeout=15.0, tentativas=2)
    except Exception as exc:  # noqa: BLE001
        print(f"[sinais] aviso X/trends24: {exc}")
        return []

    listas = _RE_LISTA_T24.findall(pagina)
    if not listas:
        return []

    # Lê as 3 listas mais recentes para capturar os assuntos ativos nas últimas horas com ranking
    vistos: dict[str, dict[str, Any]] = {}
    for idx_bloco, bloco in enumerate(listas[:3]):
        for pos, m in enumerate(_RE_ITEM_T24.finditer(bloco), start=1):
            termo = limpar_espacos(html.unescape(m.group(1)), 100)
            if not termo:
                continue
            chave = termo.lower()
            bruto_num = int(m.group(2)) if (m.group(2) and m.group(2).isdigit()) else 0
            rotulo_vol = limpar_espacos(m.group(3) or "", 24)
            if chave not in vistos:
                q = urllib.parse.quote_plus(termo)
                vistos[chave] = {
                    "fonte": "X",
                    "posicao": pos if idx_bloco == 0 else 50 + pos,
                    "termo": termo,
                    "posts_num": bruto_num,
                    "volume": rotulo_vol or (f"{bruto_num:,}".replace(",", ".") if bruto_num else f"#{pos} BR"),
                    "url": f"https://x.com/search?q={q}",
                    "aparicoes_recentes": 1,
                }
            else:
                vistos[chave]["aparicoes_recentes"] += 1
                if bruto_num > vistos[chave]["posts_num"]:
                    vistos[chave]["posts_num"] = bruto_num
                    if rotulo_vol:
                        vistos[chave]["volume"] = rotulo_vol

    ordenados = sorted(vistos.values(), key=lambda x: (x["posicao"], -x["posts_num"]))
    return ordenados[:35]


def coletar() -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "sinais.json"
    ref = agora_utc()
    google = _coletar_google_trends()
    x_br = _coletar_x_trends24()

    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": bool(google or x_br),
        "google_trends": google,
        "x_trends": x_br,
    }
    gravar_json(arq_saida, pacote)
    print(f"[sinais] Google Trends={len(google)}, X Brasil={len(x_br)}.")
    return pacote


if __name__ == "__main__":
    coletar()
