"""Coletor autoral de redes abertas: Bluesky (ATProto API pública) e Telegram (canais web públicos)."""
from __future__ import annotations

import html
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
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
    parse_iso_utc,
)

JANELA_HORAS = 72
BSKY_API = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"

_RE_TG_POST = re.compile(r'data-post="([^"]+)"')
_RE_TG_TEXTO = re.compile(r'<div[^>]*class="[^"]*tgme_widget_message_text[^"]*"[^>]*>([\s\S]*?)</div>')
_RE_TG_VIEWS = re.compile(r'<span[^>]*class="[^"]*tgme_widget_message_views[^"]*"[^>]*>([^<]+)</span>')
_RE_TG_DATA = re.compile(r'<time[^>]*datetime="([^"]+)"')
_RE_TAGS = re.compile(r"<[^>]+>")


def _converter_views_curto(txt: str) -> int:
    limpo = txt.strip().upper().replace(" ", "")
    if not limpo:
        return 0
    mult = 1
    if limpo.endswith("K"):
        mult = 1_000
        limpo = limpo[:-1]
    elif limpo.endswith("M"):
        mult = 1_000_000
        limpo = limpo[:-1]
    try:
        return int(float(limpo.replace(",", ".")) * mult)
    except ValueError:
        return 0


def _coletar_bluesky(ator: dict[str, str], corte_dt: Any, ref_agora: Any) -> list[dict[str, Any]]:
    conta = ator["conta"]
    qs = urllib.parse.urlencode({"actor": conta, "limit": 15, "filter": "posts_no_replies"})
    try:
        dados = http_json(f"{BSKY_API}?{qs}", timeout=12.0, tentativas=2)
    except Exception:  # noqa: BLE001
        return []

    saida: list[dict[str, Any]] = []
    for entrada in dados.get("feed") or []:
        # Ignora reposts de terceiros para medir apenas a voz do próprio canal
        if entrada.get("reason"):
            continue
        post = entrada.get("post") or {}
        rec = post.get("record") or {}
        dt_pub = parse_iso_utc(str(rec.get("createdAt") or post.get("indexedAt") or ""))
        if not dt_pub or dt_pub < corte_dt:
            continue

        # Texto principal + título de card externo se houver
        partes_txt = [str(rec.get("text") or "")]
        embed = post.get("embed") or {}
        ext = embed.get("external") or (embed.get("media") or {}).get("external") or {}
        if ext.get("title"):
            partes_txt.append(str(ext["title"]))
        texto = limpar_espacos(" — ".join(p for p in partes_txt if p.strip()), 320)
        if not texto:
            continue

        uri = str(post.get("uri") or "")
        rkey = uri.rsplit("/", 1)[-1] if "/" in uri else ""
        handle = (post.get("author") or {}).get("handle") or conta
        url = f"https://bsky.app/profile/{handle}/post/{rkey}" if rkey else f"https://bsky.app/profile/{handle}"

        likes = int(post.get("likeCount") or 0)
        reposts = int(post.get("repostCount") or 0)
        respostas = int(post.get("replyCount") or 0)
        engajamento = likes + reposts * 2 + respostas
        horas = max(0.5, (ref_agora - dt_pub).total_seconds() / 3600.0)

        saida.append({
            "rede": "Bluesky",
            "id": uri or f"bsky:{conta}:{iso_utc(dt_pub)}",
            "titulo": texto,
            "resumo": "",
            "url": url,
            "publicado_em": iso_utc(dt_pub),
            "horas_idade": round(horas, 1),
            "views": 0,
            "likes": likes,
            "comentarios": respostas,
            "compartilhamentos": reposts,
            "engajamento": engajamento,
            "vph": round(engajamento / max(horas, 1.0)),
            "canal": ator["nome"],
            "conta": handle,
            "grupo": ator["grupo"],
            "campo": ator["campo"],
        })
    return saida


def _coletar_telegram(ator: dict[str, str], corte_dt: Any, ref_agora: Any) -> list[dict[str, Any]]:
    conta = ator["conta"].lstrip("@")
    try:
        pagina = http_texto(f"https://t.me/s/{conta}", timeout=14.0, tentativas=2)
    except Exception:  # noqa: BLE001
        return []

    blocos = pagina.split("tgme_widget_message_wrap")[1:]
    saida: list[dict[str, Any]] = []
    for b in blocos[-18:]:
        m_post = _RE_TG_POST.search(b)
        m_data = _RE_TG_DATA.search(b)
        if not m_post or not m_data:
            continue
        dt_pub = parse_iso_utc(m_data.group(1))
        if not dt_pub or dt_pub < corte_dt:
            continue
        m_txt = _RE_TG_TEXTO.search(b)
        if not m_txt:
            continue
        bruto = re.sub(r"<br\s*/?>", " ", m_txt.group(1), flags=re.I)
        limpo = limpar_espacos(html.unescape(_RE_TAGS.sub(" ", bruto)), 320)
        if not limpo:
            continue

        m_views = _RE_TG_VIEWS.search(b)
        views = _converter_views_curto(m_views.group(1)) if m_views else 0
        horas = max(0.5, (ref_agora - dt_pub).total_seconds() / 3600.0)
        vph = round(views / max(horas, 1.0))
        post_ref = m_post.group(1)

        saida.append({
            "rede": "Telegram",
            "id": f"tg:{post_ref}",
            "titulo": limpo,
            "resumo": "",
            "url": f"https://t.me/{post_ref}",
            "publicado_em": iso_utc(dt_pub),
            "horas_idade": round(horas, 1),
            "views": views,
            "likes": 0,
            "comentarios": 0,
            "compartilhamentos": 0,
            "engajamento": views,
            "vph": int(vph),
            "canal": ator["nome"],
            "conta": conta,
            "grupo": ator["grupo"],
            "campo": ator["campo"],
        })
    return saida


def coletar() -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "redes.json"
    contas = ler_json(PASTA_CONFIG / "fontes_redes.json", [])
    ref = agora_utc()
    corte = ref - timedelta(hours=JANELA_HORAS)

    itens: list[dict[str, Any]] = []
    contas_ativas = {"Bluesky": 0, "Telegram": 0}

    with ThreadPoolExecutor(max_workers=10) as pool:
        futuros = {}
        for c in contas:
            rede = c.get("rede")
            if rede == "Bluesky":
                futuros[pool.submit(_coletar_bluesky, c, corte, ref)] = "Bluesky"
            elif rede == "Telegram":
                futuros[pool.submit(_coletar_telegram, c, corte, ref)] = "Telegram"

        for fut in as_completed(futuros):
            rede_nome = futuros[fut]
            res = fut.result()
            if res:
                contas_ativas[rede_nome] += 1
                itens.extend(res)

    itens.sort(key=lambda x: x["publicado_em"], reverse=True)
    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": True,
        "contas_monitoradas": len(contas),
        "contas_ativas_72h": contas_ativas,
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    n_bsky = sum(1 for x in itens if x["rede"] == "Bluesky")
    n_tg = sum(1 for x in itens if x["rede"] == "Telegram")
    print(f"[redes] Bluesky={n_bsky} ({contas_ativas['Bluesky']} contas), Telegram={n_tg} ({contas_ativas['Telegram']} canais).")
    return pacote


if __name__ == "__main__":
    coletar()
