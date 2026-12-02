"""Coletor autoral de perfis públicos do Kwai com cache por perfil (TTL 3,5h) e extração segura de estado."""
from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .comum import (
    PASTA_CACHE,
    PASTA_COLETA,
    PASTA_CONFIG,
    agora_utc,
    env_float,
    env_int,
    gravar_json,
    http_texto,
    iso_utc,
    ler_json,
    limpar_espacos,
)

JANELA_HORAS = 72
TTL_PERFIL_S = int(3.5 * 3600)
PAUSA_REQ_S = 2.0

_RE_BLOCO_NUXT = re.compile(r"<script[^>]*>\s*(window\.__NUXT__\s*=[\s\S]*?)</script>", re.I)

_NODE_EXTRATOR = (
    "const vm=require('vm'),fs=require('fs');"
    "const src=fs.readFileSync(0,'utf8');"
    "const ctx={window:{}};"
    "vm.runInNewContext(src,ctx,{timeout:600});"
    "const feeds=(((ctx.window.__NUXT__||{}).data||[])[0]||{}).feedsData||{};"
    "process.stdout.write(JSON.stringify(feeds.feeds||[]));"
)


def _extrair_feeds_nuxt(html_pagina: str) -> list[dict[str, Any]]:
    m = _RE_BLOCO_NUXT.search(html_pagina)
    if not m:
        return []
    try:
        proc = subprocess.run(
            ["node", "-e", _NODE_EXTRATOR],
            input=m.group(1).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=4,
            check=True,
        )
        dados = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        return dados if isinstance(dados, list) else []
    except Exception:  # noqa: BLE001
        return []


def _ler_perfil_kwai(perfil: dict[str, str], pasta_cache: Any, ref_ts: float, pausa_s: float) -> tuple[list[dict[str, Any]], bool]:
    conta = perfil["conta"]
    arq_cache = pasta_cache / f"{conta.lower()}.json"
    cache = ler_json(arq_cache)
    if isinstance(cache, dict) and (ref_ts - float(cache.get("coletado_ts") or 0)) < TTL_PERFIL_S:
        return cache.get("feeds") or [], False

    url = f"https://www.kwai.com/@{conta}"
    try:
        html_txt = http_texto(url, timeout=15.0, tentativas=2)
        feeds = _extrair_feeds_nuxt(html_txt)
        gravar_json(arq_cache, {"coletado_ts": ref_ts, "feeds": feeds})
        if pausa_s > 0:
            time.sleep(pausa_s)
        return feeds, True
    except Exception as exc:  # noqa: BLE001
        print(f"[kwai] aviso @{conta}: {exc}")
        if isinstance(cache, dict):
            return cache.get("feeds") or [], False
        return [], False


def coletar() -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "kwai.json"
    perfis = ler_json(PASTA_CONFIG / "fontes_kwai.json", [])
    max_perfis = env_int("KWAI_MAX_PERFIS", len(perfis))
    pausa_s = env_float("KWAI_PAUSA_S", PAUSA_REQ_S)

    pasta_cache = PASTA_CACHE / "kwai_perfis"
    pasta_cache.mkdir(parents=True, exist_ok=True)

    ref = agora_utc()
    ref_ts = ref.timestamp()
    corte_dt = ref - timedelta(hours=JANELA_HORAS)

    itens: list[dict[str, Any]] = []
    vistos: set[str] = set()
    requisicoes_rede = 0

    for perfil in perfis[:max_perfis]:
        feeds, buscou_rede = _ler_perfil_kwai(perfil, pasta_cache, ref_ts, pausa_s)
        if buscou_rede:
            requisicoes_rede += 1
        for f in feeds:
            if not isinstance(f, dict):
                continue
            vid = str(f.get("photo_id_str") or f.get("photo_id") or "").strip()
            ts_ms = int(f.get("timestamp") or 0)
            if not vid or vid in vistos or ts_ms <= 0:
                continue
            dt_pub = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
            if dt_pub < corte_dt:
                continue
            legenda = limpar_espacos(f.get("caption") or f.get("coverCaption") or "", 280)
            if not legenda:
                continue
            vistos.add(vid)
            views = int(f.get("view_count") or f.get("viewCount") or 0)
            likes = int(f.get("like_count") or f.get("likeCount") or 0)
            comentarios = int(f.get("comment_count") or 0)
            compartilhamentos = int(f.get("forward_count") or 0)
            horas = max(0.5, (ref - dt_pub).total_seconds() / 3600.0)
            vph = round(views / max(horas, 1.0))
            kwai_id = str(f.get("kwai_id") or perfil["conta"]).strip()
            itens.append({
                "rede": "Kwai",
                "id": vid,
                "titulo": legenda,
                "resumo": "",
                "url": f"https://www.kwai.com/@{kwai_id}/video/{vid}",
                "publicado_em": iso_utc(dt_pub),
                "horas_idade": round(horas, 1),
                "views": views,
                "likes": likes,
                "comentarios": comentarios,
                "compartilhamentos": compartilhamentos,
                "vph": int(vph),
                "canal": perfil["nome"],
                "conta": kwai_id,
                "grupo": perfil["grupo"],
                "campo": perfil["campo"],
                "nicho": perfil.get("nicho", ""),
            })

    itens.sort(key=lambda x: (-x["vph"], -x["views"]))
    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": True,
        "perfis_monitorados": min(len(perfis), max_perfis),
        "perfis_atualizados_rede": requisicoes_rede,
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    print(f"[kwai] {len(itens)} vídeos (72h), {requisicoes_rede} perfis relidos na rede.")
    return pacote


if __name__ == "__main__":
    coletar()
