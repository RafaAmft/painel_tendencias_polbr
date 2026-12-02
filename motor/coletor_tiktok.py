"""Coletor autoral do TikTok via API REST da Apify com Bearer token e intervalo configurável."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from .comum import (
    PASTA_COLETA,
    PASTA_CONFIG,
    agora_utc,
    env_float,
    env_int,
    gravar_json,
    http_json,
    iso_utc,
    ler_json,
    limpar_espacos,
    parse_iso_utc,
)


def _extrair_dt_tiktok(item: dict[str, Any]) -> datetime | None:
    iso = item.get("createTimeISO") or ""
    dt = parse_iso_utc(str(iso))
    if dt:
        return dt
    ts = item.get("createTime")
    if ts:
        try:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc)
        except (ValueError, TypeError):
            pass
    vid = str(item.get("id") or "")
    if vid.isdigit() and int(vid) > (1 << 32):
        return datetime.fromtimestamp(int(vid) >> 32, tz=timezone.utc)
    return None


def coletar(forcar: bool = False) -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "tiktok.json"
    cfg = ler_json(PASTA_CONFIG / "fontes_tiktok.json", {})
    token = os.environ.get("APIFY_TOKEN", "").strip()
    intervalo_h = env_float("TIKTOK_INTERVALO_H", float(cfg.get("intervalo_horas_padrao") or 168))
    por_tag = env_int("TIKTOK_POR_HASHTAG", int(cfg.get("resultados_por_hashtag") or 10))
    actor = os.environ.get("APIFY_ACTOR", "").strip() or cfg.get("actor_padrao") or "clockworks~tiktok-scraper"
    janela_h = int(cfg.get("janela_horas") or 72)

    anterior = ler_json(arq_saida)
    ref = agora_utc()

    if not token:
        if anterior:
            print("[tiktok] APIFY_TOKEN ausente; reutilizando última coleta salva.")
            return anterior
        vazio = {"gerado_em": iso_utc(ref), "ativo": False, "motivo": "sem_apify_token", "itens": []}
        gravar_json(arq_saida, vazio)
        return vazio

    if not forcar and isinstance(anterior, dict) and anterior.get("itens"):
        dt_ant = parse_iso_utc(str(anterior.get("ultima_chamada_apify") or anterior.get("gerado_em") or ""))
        if dt_ant:
            horas_passadas = (ref - dt_ant).total_seconds() / 3600.0
            if horas_passadas < intervalo_h:
                print(
                    f"[tiktok] dentro do intervalo ({horas_passadas:.1f}h < {intervalo_h:.0f}h); "
                    f"mantendo {len(anterior['itens'])} vídeos em cache."
                )
                return anterior

    hashtags = cfg.get("hashtags") or ["politicabrasil", "economiabrasil"]
    perfis_campo: dict[str, str] = {
        k.lower(): v for k, v in (cfg.get("perfis_campo") or {}).items()
    }

    url = f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items?timeout=180"
    payload = json.dumps({
        "hashtags": hashtags,
        "resultsPerPage": por_tag,
        "shouldDownloadVideos": False,
        "shouldDownloadCovers": False,
        "shouldDownloadSubtitles": False,
    }).encode("utf-8")

    try:
        brutos = http_json(
            url,
            metodo="POST",
            corpo=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            timeout=195.0,
            tentativas=1,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[tiktok] aviso Apify falhou ({type(exc).__name__}: {str(exc)[:140]})")
        if anterior:
            return anterior
        vazio = {"gerado_em": iso_utc(ref), "ativo": False, "motivo": "erro_apify", "itens": []}
        gravar_json(arq_saida, vazio)
        return vazio

    corte = ref - timedelta(hours=janela_h)
    itens: list[dict[str, Any]] = []
    vistos: set[str] = set()

    for row in brutos if isinstance(brutos, list) else []:
        if not isinstance(row, dict):
            continue
        vid = str(row.get("id") or "").strip()
        dt_pub = _extrair_dt_tiktok(row)
        if not vid or vid in vistos or not dt_pub or dt_pub < corte:
            continue
        texto = limpar_espacos(row.get("text") or "", 280)
        if not texto:
            continue
        vistos.add(vid)
        autor = row.get("authorMeta") or {}
        conta = str(autor.get("name") or row.get("author") or "").strip().lstrip("@")
        nome_canal = str(autor.get("nickName") or conta or "TikTok").strip()
        campo = perfis_campo.get(conta.lower(), "veiculos")

        views = int(row.get("playCount") or 0)
        likes = int(row.get("diggCount") or 0)
        comentarios = int(row.get("commentCount") or 0)
        compartilhamentos = int(row.get("shareCount") or 0)
        horas = max(0.5, (ref - dt_pub).total_seconds() / 3600.0)
        vph = round(views / max(horas, 1.0))
        web_url = str(row.get("webVideoUrl") or f"https://www.tiktok.com/@{conta}/video/{vid}")

        itens.append({
            "rede": "TikTok",
            "id": vid,
            "titulo": texto,
            "resumo": "",
            "url": web_url,
            "publicado_em": iso_utc(dt_pub),
            "horas_idade": round(horas, 1),
            "views": views,
            "likes": likes,
            "comentarios": comentarios,
            "compartilhamentos": compartilhamentos,
            "vph": int(vph),
            "canal": nome_canal,
            "conta": conta,
            "grupo": campo,
            "campo": campo,
            "nicho": "tiktok",
        })

    itens.sort(key=lambda x: (-x["vph"], -x["views"]))
    pacote = {
        "gerado_em": iso_utc(ref),
        "ultima_chamada_apify": iso_utc(ref),
        "ativo": True,
        "actor": actor,
        "intervalo_h": intervalo_h,
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    print(f"[tiktok] {len(itens)} vídeos coletados via Apify ({actor}).")
    return pacote


if __name__ == "__main__":
    coletar(forcar="--forcar" in sys.argv)
