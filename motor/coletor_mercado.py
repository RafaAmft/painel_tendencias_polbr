"""Coletor autoral de indicadores financeiros/macroeconômicos (Yahoo Finance + BCB SGS) e manchetes RSS da imprensa."""
from __future__ import annotations

import email.utils
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timezone
from typing import Any

from .comum import (
    PASTA_COLETA,
    PASTA_CONFIG,
    agora_utc,
    gravar_json,
    http_json,
    http_texto,
    iso_utc,
    ler_json,
    limpar_espacos,
    normalizar_ascii,
)

_RE_TAG_HTML = re.compile(r"<[^>]+>")
_RE_IMG_SRC = re.compile(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', re.I)

TEMAS_MERCADO = (
    ("juros_inflacao", "Juros & Inflação", re.compile(r"\b(selic|copom|juros|ipca|inflacao|banco central|galipolo|focus)\b")),
    ("fiscal", "Fiscal & Tributos", re.compile(r"\b(arcabouco|fiscal|deficit|superavit|orcamento|imposto|tributa|iof|haddad|fazenda|receita federal|gastos)\b")),
    ("cambio_bolsa", "Bolsa & Câmbio", re.compile(r"\b(ibovespa|dolar|cambio|bolsa|acoes|petrobras|vale|itau|bradesco|faria lima|dividendos?)\b")),
    ("trabalho_renda", "Trabalho & Renda", re.compile(r"\b(emprego|desemprego|salario|inss|aposentadoria|6x1|clt|fgts|bolsa familia)\b")),
    ("politica", "Brasília & Poder", re.compile(r"\b(lula|congresso|camara|senado|stf|planalto|governo|eleic|moraes|tarcisio|bolsonaro)\b")),
    ("externo", " Internacional", re.compile(r"\b(trump|eua|fed|china|europa|petroleo|brent|tarifa|argentina|milei|guerra)\b")),
)


def _serie_bcb_sgs(codigo: int, ultimos: int = 15) -> list[dict[str, Any]]:
    url = f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados/ultimos/{min(ultimos, 20)}?formato=json"
    dados = http_json(url, timeout=15.0, tentativas=2)
    pontos: list[dict[str, Any]] = []
    for row in dados if isinstance(dados, list) else []:
        try:
            val = float(str(row.get("valor") or "").replace(",", "."))
            pontos.append({"data": str(row.get("data") or ""), "valor": val})
        except ValueError:
            continue
    return pontos


def _cotacao_yahoo(cfg_ativo: dict[str, Any]) -> dict[str, Any] | None:
    simb = urllib.parse.quote(cfg_ativo["simbolo"], safe="")
    for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{simb}?range=1mo&interval=1d"
        try:
            dados = http_json(url, timeout=12.0, tentativas=1)
            res = ((dados.get("chart") or {}).get("result") or [None])[0]
            if not res:
                continue
            fechamentos = (((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
            timestamps = res.get("timestamp") or []
            serie: list[float] = []
            datas: list[str] = []
            for ts, val in zip(timestamps, fechamentos):
                if val is not None:
                    serie.append(round(float(val), 4))
                    datas.append(agora_utc().fromtimestamp(ts, tz=timezone.utc).strftime("%d/%m"))
            meta = res.get("meta") or {}
            preco_atual = meta.get("regularMarketPrice")
            if preco_atual is not None and serie:
                serie[-1] = round(float(preco_atual), 4)
            elif preco_atual is not None:
                serie.append(round(float(preco_atual), 4))
            if not serie:
                continue
            atual = serie[-1]
            anterior = serie[-2] if len(serie) >= 2 else float(meta.get("previousClose") or atual)
            var_pct = ((atual / anterior) - 1.0) * 100.0 if anterior else 0.0
            return {
                "id": cfg_ativo["id"],
                "nome": cfg_ativo["nome"],
                "grupo": cfg_ativo["grupo"],
                "unidade": cfg_ativo["unidade"],
                "decimais": int(cfg_ativo.get("decimais", 2)),
                "valor": round(atual, int(cfg_ativo.get("decimais", 2))),
                "variacao": round(var_pct, 2),
                "tipo_variacao": "%",
                "data_ref": datas[-1] if datas else "",
                "serie": serie[-22:],
                "fonte": "Yahoo Finance",
            }
        except Exception:  # noqa: BLE001
            continue

    # Fallback oficial Banco Central PTAX para câmbio (Dólar/Euro) se o Yahoo limitar IP
    cod_bcb = cfg_ativo.get("bcb_fallback")
    if cod_bcb:
        try:
            pts = _serie_bcb_sgs(int(cod_bcb), 15)
            if pts:
                atual = pts[-1]["valor"]
                ant = pts[-2]["valor"] if len(pts) >= 2 else atual
                var_pct = ((atual / ant) - 1.0) * 100.0 if ant else 0.0
                return {
                    "id": cfg_ativo["id"],
                    "nome": cfg_ativo["nome"],
                    "grupo": cfg_ativo["grupo"],
                    "unidade": cfg_ativo["unidade"],
                    "decimais": int(cfg_ativo.get("decimais", 4)),
                    "valor": round(atual, int(cfg_ativo.get("decimais", 4))),
                    "variacao": round(var_pct, 2),
                    "tipo_variacao": "%",
                    "data_ref": pts[-1]["data"],
                    "serie": [round(p["valor"], 4) for p in pts],
                    "fonte": "BCB PTAX",
                }
        except Exception:  # noqa: BLE001
            pass
    return None


def _indicador_bcb(cfg_serie: dict[str, Any]) -> dict[str, Any] | None:
    try:
        pts = _serie_bcb_sgs(int(cfg_serie["codigo"]), int(cfg_serie.get("ultimos") or 12))
        if not pts:
            return None
        atual = pts[-1]["valor"]
        ant = pts[-2]["valor"] if len(pts) >= 2 else atual
        var_pp = atual - ant
        return {
            "id": cfg_serie["id"],
            "nome": cfg_serie["nome"],
            "grupo": cfg_serie["grupo"],
            "unidade": cfg_serie["unidade"],
            "decimais": 2,
            "valor": round(atual, 2),
            "variacao": round(var_pp, 2),
            "tipo_variacao": cfg_serie.get("tipo_variacao") or "pp",
            "data_ref": pts[-1]["data"],
            "serie": [round(p["valor"], 2) for p in pts],
            "fonte": f"BCB SGS #{cfg_serie['codigo']}",
        }
    except Exception as exc:  # noqa: BLE001
        print(f"[mercado] aviso BCB {cfg_serie['id']}: {exc}")
        return None


def _parse_data_rss(pub_txt: str) -> str:
    if not pub_txt:
        return ""
    try:
        dt = email.utils.parsedate_to_datetime(pub_txt.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return iso_utc(dt)
    except Exception:  # noqa: BLE001
        return ""


def _extrair_imagem_item(elem: ET.Element, desc_bruta: str) -> str:
    for filho in elem.iter():
        tag_local = filho.tag.rsplit("}", 1)[-1].lower()
        if tag_local in ("content", "thumbnail", "enclosure"):
            url = (filho.attrib.get("url") or "").strip()
            tipo = (filho.attrib.get("type") or "").lower()
            if url.startswith("http") and (not tipo or "image" in tipo or tag_local != "enclosure"):
                return url
    m = _RE_IMG_SRC.search(desc_bruta or "")
    return m.group(1) if m else ""


def _ler_feed_rss(fonte: dict[str, str]) -> list[dict[str, Any]]:
    xml_txt = http_texto(fonte["url"], timeout=14.0, tentativas=2)
    raiz = ET.fromstring(xml_txt)
    noticias: list[dict[str, Any]] = []

    itens_xml = raiz.findall(".//item") or raiz.findall(".//{http://www.w3.org/2005/Atom}entry")
    for it in itens_xml[:22]:
        titulo_raw = it.findtext("title") or it.findtext("{http://www.w3.org/2005/Atom}title") or ""
        link = (it.findtext("link") or "").strip()
        if not link:
            lk_el = it.find("{http://www.w3.org/2005/Atom}link")
            if lk_el is not None:
                link = (lk_el.attrib.get("href") or "").strip()
        desc_bruta = it.findtext("description") or it.findtext("{http://www.w3.org/2005/Atom}summary") or ""
        pub_raw = (
            it.findtext("pubDate")
            or it.findtext("{http://purl.org/dc/elements/1.1/}date")
            or it.findtext("{http://www.w3.org/2005/Atom}updated")
            or ""
        )

        titulo = limpar_espacos(html.unescape(_RE_TAG_HTML.sub(" ", titulo_raw)), 190)
        resumo = limpar_espacos(html.unescape(_RE_TAG_HTML.sub(" ", desc_bruta)), 240)
        if not titulo or not link.startswith("http"):
            continue

        alvo_norm = normalizar_ascii(f"{titulo} {resumo}")
        temas = [tid for tid, _, reg in TEMAS_MERCADO if reg.search(alvo_norm)]
        if fonte.get("secao") == "geral" and not temas:
            continue

        noticias.append({
            "titulo": titulo,
            "resumo": resumo,
            "url": link,
            "veiculo": fonte["nome"],
            "secao": fonte.get("secao", "economia"),
            "foto": _extrair_imagem_item(it, desc_bruta),
            "publicado_em": _parse_data_rss(pub_raw),
            "temas": temas or [fonte.get("secao", "economia")],
        })
    return noticias


def coletar() -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "mercado.json"
    cfg = ler_json(PASTA_CONFIG / "fontes_mercado.json", {})
    ref = agora_utc()

    ativos_cfg = cfg.get("yahoo_ativos") or []
    series_cfg = cfg.get("bcb_series") or []
    feeds_cfg = cfg.get("rss_imprensa") or []

    indicadores_map: dict[str, dict[str, Any]] = {}
    manchetes_brutas: list[dict[str, Any]] = []
    status_feeds: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=10) as pool:
        futs_yahoo = {pool.submit(_cotacao_yahoo, a): a["id"] for a in ativos_cfg}
        futs_bcb = {pool.submit(_indicador_bcb, s): s["id"] for s in series_cfg}
        futs_rss = {pool.submit(_ler_feed_rss, f): f["nome"] for f in feeds_cfg}

        for fut in as_completed(futs_yahoo):
            res = fut.result()
            if res:
                indicadores_map[res["id"]] = res

        for fut in as_completed(futs_bcb):
            res = fut.result()
            if res:
                indicadores_map[res["id"]] = res

        for fut in as_completed(futs_rss):
            nome_f = futs_rss[fut]
            try:
                lista = fut.result()
                manchetes_brutas.extend(lista)
                status_feeds.append({"fonte": nome_f, "ok": True, "itens": len(lista)})
            except Exception as exc:  # noqa: BLE001
                status_feeds.append({"fonte": nome_f, "ok": False, "erro": str(exc)[:80]})

    ordem_ids = [a["id"] for a in ativos_cfg] + [s["id"] for s in series_cfg]
    indicadores = [indicadores_map[i] for i in ordem_ids if i in indicadores_map]

    # Deduplica manchetes por título normalizado e ordena da mais recente para a mais antiga
    vistos: set[str] = set()
    manchetes: list[dict[str, Any]] = []
    manchetes_brutas.sort(key=lambda n: n.get("publicado_em") or "", reverse=True)
    for m in manchetes_brutas:
        chave = re.sub(r"[^a-z0-9]+", " ", normalizar_ascii(m["titulo"])).strip()[:85]
        if not chave or chave in vistos:
            continue
        vistos.add(chave)
        manchetes.append(m)

    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": bool(indicadores or manchetes),
        "temas_disponiveis": [{"id": tid, "nome": tnome} for tid, tnome, _ in TEMAS_MERCADO],
        "indicadores": indicadores,
        "manchetes": manchetes[:75],
        "fontes_status": status_feeds,
    }
    gravar_json(arq_saida, pacote)
    print(f"[mercado] {len(indicadores)} indicadores, {len(pacote['manchetes'])} manchetes deduplicadas.")
    return pacote


if __name__ == "__main__":
    coletar()
