"""Coletor autoral do YouTube via Data API v3 (uploads UU... + estatísticas em lotes de 50)."""
from __future__ import annotations

import os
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
    iso_utc,
    ler_json,
    limpar_espacos,
    parse_iso_utc,
)

JANELA_HORAS = 72
MAX_ITENS_CANAL = 10
API_BASE = "https://www.googleapis.com/youtube/v3"


def _playlist_uploads(channel_id: str) -> str:
    cid = channel_id.strip()
    if cid.startswith("UC") and len(cid) > 4:
        return "UU" + cid[2:]
    return cid


def _coletar_recentes_canal(canal: dict[str, str], api_key: str, corte_dt: Any) -> list[dict[str, Any]]:
    playlist_id = _playlist_uploads(canal["channel_id"])
    params = urllib.parse.urlencode({
        "part": "snippet,contentDetails",
        "playlistId": playlist_id,
        "maxResults": MAX_ITENS_CANAL,
        "key": api_key,
    })
    url = f"{API_BASE}/playlistItems?{params}"
    try:
        dados = http_json(url, timeout=15.0, tentativas=2)
    except Exception:  # noqa: BLE001
        return []

    recentes: list[dict[str, Any]] = []
    for item in dados.get("items") or []:
        snip = item.get("snippet") or {}
        cdet = item.get("contentDetails") or {}
        vid = cdet.get("videoId") or (snip.get("resourceId") or {}).get("videoId") or ""
        pub_iso = cdet.get("videoPublishedAt") or snip.get("publishedAt") or ""
        dt_pub = parse_iso_utc(pub_iso)
        if not vid or not dt_pub or dt_pub < corte_dt:
            continue
        titulo = limpar_espacos(snip.get("title") or "", 200)
        if not titulo or titulo.lower() in ("private video", "deleted video"):
            continue
        recentes.append({
            "video_id": vid,
            "titulo": titulo,
            "descricao_curta": limpar_espacos(snip.get("description") or "", 240),
            "publicado_em": iso_utc(dt_pub),
            "dt_pub": dt_pub,
            "canal_handle": canal["handle"],
            "canal_nome": canal["nome"],
            "canal_id": canal["channel_id"],
            "grupo": canal["grupo"],
            "campo": canal["campo"],
            "nicho": canal.get("nicho", ""),
        })
    return recentes


def _enriquecer_estatisticas(videos: list[dict[str, Any]], api_key: str, ref_agora: Any) -> list[dict[str, Any]]:
    mapa_stats: dict[str, dict[str, Any]] = {}
    ids = [v["video_id"] for v in videos]
    for ini in range(0, len(ids), 50):
        bloco = ids[ini : ini + 50]
        params = urllib.parse.urlencode({
            "part": "statistics,liveBroadcastContent" if False else "statistics,snippet",
            "id": ",".join(bloco),
            "key": api_key,
        })
        try:
            dados = http_json(f"{API_BASE}/videos?{params}", timeout=20.0, tentativas=2)
        except Exception as exc:  # noqa: BLE001
            print(f"[youtube] aviso em lote statistics: {exc}")
            continue
        for it in dados.get("items") or []:
            mapa_stats[it.get("id", "")] = {
                "stats": it.get("statistics") or {},
                "live": (it.get("snippet") or {}).get("liveBroadcastContent") or "none",
            }

    saida: list[dict[str, Any]] = []
    for v in videos:
        info = mapa_stats.get(v["video_id"])
        if not info:
            continue
        if info["live"] == "upcoming":
            continue
        st = info["stats"]
        views = int(st.get("viewCount") or 0)
        likes = int(st.get("likeCount") or 0)
        comentarios = int(st.get("commentCount") or 0)
        horas = max(0.5, (ref_agora - v["dt_pub"]).total_seconds() / 3600.0)
        vph = round(views / max(horas, 1.0))
        saida.append({
            "rede": "YouTube",
            "id": v["video_id"],
            "titulo": v["titulo"],
            "resumo": v["descricao_curta"],
            "url": f"https://www.youtube.com/watch?v={v['video_id']}",
            "publicado_em": v["publicado_em"],
            "horas_idade": round(horas, 1),
            "views": views,
            "likes": likes,
            "comentarios": comentarios,
            "vph": int(vph),
            "canal": v["canal_nome"],
            "conta": v["canal_handle"],
            "grupo": v["grupo"],
            "campo": v["campo"],
            "nicho": v["nicho"],
        })
    saida.sort(key=lambda x: (-x["vph"], -x["views"]))
    return saida


def coletar() -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "youtube.json"
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    canais = ler_json(PASTA_CONFIG / "fontes_youtube.json", [])

    if not api_key:
        anterior = ler_json(arq_saida)
        if anterior:
            print("[youtube] YOUTUBE_API_KEY ausente; mantendo coleta anterior em disco.")
            return anterior
        vazio = {"gerado_em": iso_utc(), "ativo": False, "canais_lidos": 0, "itens": []}
        gravar_json(arq_saida, vazio)
        return vazio

    ref = agora_utc()
    corte = ref - timedelta(hours=JANELA_HORAS)
    brutos: list[dict[str, Any]] = []
    canais_com_item = 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_coletar_recentes_canal, c, api_key, corte) for c in canais]
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                canais_com_item += 1
                brutos.extend(res)

    # Deduplica por video_id preservando o primeiro canal
    vistos: set[str] = set()
    unicos: list[dict[str, Any]] = []
    for v in brutos:
        if v["video_id"] not in vistos:
            vistos.add(v["video_id"])
            unicos.append(v)

    itens = _enriquecer_estatisticas(unicos, api_key, ref)
    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": True,
        "canais_total": len(canais),
        "canais_ativos_72h": canais_com_item,
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    print(f"[youtube] {len(itens)} vídeos (72h) em {canais_com_item}/{len(canais)} canais.")
    return pacote


if __name__ == "__main__":
    coletar()
