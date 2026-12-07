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
from .diagnostico import (
    descartar,
    marcar_ultimo,
    novo_diag,
    registrar_erro,
    resumir_cobertura,
    saude_por_diagnostico,
    separar_pausadas,
    status_por_conteudo,
)

JANELA_HORAS = 72
MAX_ITENS_CANAL = 10
API_BASE = "https://www.googleapis.com/youtube/v3"
# Versão da regra de coleta (ver motor/diagnostico.py e docs/AUDITORIA.md)
VERSAO_COLETOR = 1


def _playlist_uploads(channel_id: str) -> str:
    cid = channel_id.strip()
    if cid.startswith("UC") and len(cid) > 4:
        return "UU" + cid[2:]
    return cid


def _coletar_recentes_canal(canal: dict[str, str], api_key: str, corte_dt: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    diag = novo_diag("YouTube", canal.get("handle", ""), canal.get("nome", ""), canal.get("campo", ""))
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
    except Exception as exc:  # noqa: BLE001
        registrar_erro(diag, exc)
        texto_erro = (diag["erro"] or "").lower()
        if diag["http"] == 404 or "playlistnotfound" in texto_erro:
            diag["status"] = "nao_encontrada"
        elif diag["http"] == 403 and ("quotaexceeded" in texto_erro or "ratelimitexceeded" in texto_erro):
            diag["status"] = "cota_excedida"
        return [], diag

    itens_api = dados.get("items") or []
    diag["lidos"] = len(itens_api)
    recentes: list[dict[str, Any]] = []
    ultimo = None
    mais_antigo = None
    for item in itens_api:
        snip = item.get("snippet") or {}
        cdet = item.get("contentDetails") or {}
        vid = cdet.get("videoId") or (snip.get("resourceId") or {}).get("videoId") or ""
        pub_iso = cdet.get("videoPublishedAt") or snip.get("publishedAt") or ""
        dt_pub = parse_iso_utc(pub_iso)
        if dt_pub:
            ultimo = dt_pub if ultimo is None or dt_pub > ultimo else ultimo
            mais_antigo = dt_pub if mais_antigo is None or dt_pub < mais_antigo else mais_antigo
        if not vid or not dt_pub or dt_pub < corte_dt:
            descartar(diag, "fora_janela")
            continue
        titulo = limpar_espacos(snip.get("title") or "", 200)
        if not titulo or titulo.lower() in ("private video", "deleted video"):
            descartar(diag, "privado_ou_removido")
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
    diag["itens"] = len(recentes)
    # Página cheia e o vídeo mais antigo dela ainda na janela: o canal publicou mais do que o coletor lê
    diag["limite"] = len(itens_api) >= MAX_ITENS_CANAL and mais_antigo is not None and mais_antigo >= corte_dt
    marcar_ultimo(diag, ultimo, agora_utc())
    return recentes, diag


def _enriquecer_estatisticas(
    videos: list[dict[str, Any]], api_key: str, ref_agora: Any, perdas: dict[str, int] | None = None
) -> list[dict[str, Any]]:
    """Junta as estatísticas; `perdas` conta por canal os vídeos que caem aqui (sem estatística ou ao vivo agendado)."""
    perdas = perdas if perdas is not None else {}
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
            perdas[v["canal_handle"]] = perdas.get(v["canal_handle"], 0) + 1
            continue
        if info["live"] == "upcoming":
            perdas[v["canal_handle"]] = perdas.get(v["canal_handle"], 0) + 1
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
    canais, pausadas = separar_pausadas(ler_json(PASTA_CONFIG / "fontes_youtube.json", []), "YouTube")

    if not api_key:
        anterior = ler_json(arq_saida)
        if anterior:
            print("[youtube] YOUTUBE_API_KEY ausente; mantendo coleta anterior em disco.")
            return {**anterior, "saude_fonte": {
                "status": "degradado",
                "motivo": f"YOUTUBE_API_KEY ausente; reaproveitando a coleta de {anterior.get('gerado_em')}",
            }}
        vazio = {"gerado_em": iso_utc(), "ativo": False, "canais_lidos": 0, "itens": [],
                 "saude_fonte": {"status": "falhou", "motivo": "YOUTUBE_API_KEY ausente"}}
        gravar_json(arq_saida, vazio)
        return vazio

    ref = agora_utc()
    corte = ref - timedelta(hours=JANELA_HORAS)
    brutos: list[dict[str, Any]] = []
    canais_com_item = 0

    diagnosticos: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_coletar_recentes_canal, c, api_key, corte) for c in canais]
        for fut in as_completed(futs):
            res, diag = fut.result()
            diagnosticos.append(diag)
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

    perdas: dict[str, int] = {}
    itens = _enriquecer_estatisticas(unicos, api_key, ref, perdas)
    # Itens finais por canal (depois da deduplicação e das estatísticas) e status de cada canal
    finais: dict[str, int] = {}
    for it in itens:
        finais[it["conta"]] = finais.get(it["conta"], 0) + 1
    for d in diagnosticos:
        limite = d.pop("limite", False)
        if d["erro"] is not None:  # erro, nao_encontrada ou cota_excedida: já tem status
            continue
        achados = d["itens"]
        d["itens"] = finais.get(d["conta"], 0)
        if achados > d["itens"]:
            descartar(d, "sem_estatistica_ou_duplicado", achados - d["itens"])
        d["status"] = status_por_conteudo(d, limite)
    diagnosticos.sort(key=lambda d: (d["status"], d["nome"] or ""))
    cobertura = resumir_cobertura(
        diagnosticos, pausadas=pausadas, janela_horas=JANELA_HORAS, versao_coletor=VERSAO_COLETOR
    )
    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": True,
        "canais_total": len(canais),
        "canais_ativos_72h": canais_com_item,
        "pausadas": len(pausadas),
        "cobertura": cobertura,
        "diagnostico_contas": diagnosticos,
        "saude_fonte": saude_por_diagnostico(diagnosticos, "YouTube"),
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    print(f"[youtube] {len(itens)} vídeos (72h) em {canais_com_item}/{len(canais)} canais.")
    r = cobertura["por_rede"].get("YouTube") or {}
    print(f"[youtube] {r.get('entregaram', 0)}/{r.get('monitoradas', 0)} canais entregaram; status {r.get('por_status', {})}")
    for alerta in cobertura["alertas"]:
        print(f"[youtube] alerta de cobertura: {alerta}")
    return pacote


if __name__ == "__main__":
    coletar()
