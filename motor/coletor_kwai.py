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
TTL_PERFIL_S = int(3.5 * 3600)
PAUSA_REQ_S = 2.0
# Versão da regra de coleta (ver motor/diagnostico.py e docs/AUDITORIA.md)
VERSAO_COLETOR = 1

_RE_BLOCO_NUXT = re.compile(r"<script[^>]*>\s*(window\.__NUXT__\s*=[\s\S]*?)</script>", re.I)

_NODE_EXTRATOR = (
    "const vm=require('vm'),fs=require('fs');"
    "const src=fs.readFileSync(0,'utf8');"
    "const ctx={window:{}};"
    "vm.runInNewContext(src,ctx,{timeout:600});"
    "const feeds=(((ctx.window.__NUXT__||{}).data||[])[0]||{}).feedsData||{};"
    "process.stdout.write(JSON.stringify(feeds.feeds||[]));"
)


def _extrair_feeds_nuxt(html_pagina: str) -> tuple[list[dict[str, Any]], str | None]:
    """Devolve os posts do estado da página e, se não conseguiu lê-los, o motivo."""
    m = _RE_BLOCO_NUXT.search(html_pagina)
    if not m:
        return [], "sem_estado_nuxt"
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
        return (dados, None) if isinstance(dados, list) else ([], "formato_inesperado")
    except Exception as exc:  # noqa: BLE001
        return [], f"falha_extrator: {type(exc).__name__}"


def _ler_perfil_kwai(
    perfil: dict[str, str], pasta_cache: Any, ref_ts: float, pausa_s: float, diag: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """Lê o perfil (rede ou cache). Em `diag`, registra a origem dos dados, a idade do cache e qualquer falha."""
    diag = diag if diag is not None else {}
    conta = perfil["conta"]
    arq_cache = pasta_cache / f"{conta.lower()}.json"
    cache = ler_json(arq_cache)

    def _do_cache(origem: str) -> list[dict[str, Any]]:
        diag["origem"] = origem
        diag["cache_idade_h"] = round((ref_ts - float(cache.get("coletado_ts") or 0)) / 3600.0, 1)
        diag["motivo_extracao"] = cache.get("motivo_extracao")
        return cache.get("feeds") or []

    if isinstance(cache, dict) and (ref_ts - float(cache.get("coletado_ts") or 0)) < TTL_PERFIL_S:
        return _do_cache("cache"), False

    url = f"https://www.kwai.com/@{conta}"
    try:
        html_txt = http_texto(url, timeout=15.0, tentativas=2)
        feeds, motivo = _extrair_feeds_nuxt(html_txt)
        gravar_json(arq_cache, {"coletado_ts": ref_ts, "feeds": feeds, "motivo_extracao": motivo})
        diag["origem"] = "rede"
        diag["motivo_extracao"] = motivo
        if pausa_s > 0:
            time.sleep(pausa_s)
        return feeds, True
    except Exception as exc:  # noqa: BLE001
        print(f"[kwai] aviso @{conta}: {exc}")
        registrar_erro(diag, exc)
        if isinstance(cache, dict):
            return _do_cache("cache_apos_erro"), False
        diag["origem"] = None
        return [], False


def _fechar_diag_kwai(diag: dict[str, Any], n_itens: int, ultimo: Any, ref: Any) -> None:
    diag["itens"] = n_itens
    marcar_ultimo(diag, ultimo, ref)
    if diag["erro"] is not None and diag.get("origem") != "cache_apos_erro":
        if diag["http"] == 404:
            diag["status"] = "nao_encontrada"
        return  # status "erro" (ou nao_encontrada), já registrado
    if not diag["lidos"] and diag.get("motivo_extracao"):
        diag["status"] = "extracao_falhou"
        return
    diag["status"] = status_por_conteudo(diag, False)


def _saude_kwai(diagnosticos: list[dict[str, Any]]) -> dict[str, Any]:
    saude = saude_por_diagnostico(diagnosticos, "Kwai")
    apos_erro = sum(1 for d in diagnosticos if d.get("origem") == "cache_apos_erro")
    if saude["status"] == "ok" and diagnosticos and apos_erro / len(diagnosticos) >= 0.2:
        return {"status": "degradado", "motivo": f"Kwai: {apos_erro} de {len(diagnosticos)} perfis vieram do cache depois de erro"}
    return saude


def coletar() -> dict[str, Any]:
    arq_saida = PASTA_COLETA / "kwai.json"
    perfis, pausadas = separar_pausadas(ler_json(PASTA_CONFIG / "fontes_kwai.json", []), "Kwai")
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

    diagnosticos: list[dict[str, Any]] = []
    for perfil in perfis[:max_perfis]:
        diag = novo_diag("Kwai", perfil.get("conta", ""), perfil.get("nome", ""), perfil.get("campo", ""))
        feeds, buscou_rede = _ler_perfil_kwai(perfil, pasta_cache, ref_ts, pausa_s, diag)
        diagnosticos.append(diag)
        if buscou_rede:
            requisicoes_rede += 1
        diag["lidos"] = len(feeds)
        ultimo = None
        n_antes = len(itens)
        for f in feeds:
            if not isinstance(f, dict):
                descartar(diag, "invalido")
                continue
            vid = str(f.get("photo_id_str") or f.get("photo_id") or "").strip()
            ts_ms = int(f.get("timestamp") or 0)
            if not vid or ts_ms <= 0:
                descartar(diag, "invalido")
                continue
            dt_pub = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
            ultimo = dt_pub if ultimo is None or dt_pub > ultimo else ultimo
            if vid in vistos:
                descartar(diag, "duplicado")
                continue
            if dt_pub < corte_dt:
                descartar(diag, "fora_janela")
                continue
            legenda = limpar_espacos(f.get("caption") or f.get("coverCaption") or "", 280)
            if not legenda:
                descartar(diag, "sem_texto")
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
        _fechar_diag_kwai(diag, len(itens) - n_antes, ultimo, ref)

    itens.sort(key=lambda x: (-x["vph"], -x["views"]))
    diagnosticos.sort(key=lambda d: (d["status"], d["nome"] or ""))
    cobertura = resumir_cobertura(
        diagnosticos, pausadas=pausadas, janela_horas=JANELA_HORAS, versao_coletor=VERSAO_COLETOR
    )
    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": True,
        "perfis_monitorados": min(len(perfis), max_perfis),
        "perfis_atualizados_rede": requisicoes_rede,
        "pausadas": len(pausadas),
        "cobertura": cobertura,
        "diagnostico_contas": diagnosticos,
        "saude_fonte": _saude_kwai(diagnosticos),
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    print(f"[kwai] {len(itens)} vídeos (72h), {requisicoes_rede} perfis relidos na rede.")
    r = cobertura["por_rede"].get("Kwai") or {}
    origens = {}
    for d in diagnosticos:
        origens[d.get("origem") or "nenhuma"] = origens.get(d.get("origem") or "nenhuma", 0) + 1
    print(f"[kwai] {r.get('entregaram', 0)}/{r.get('monitoradas', 0)} perfis entregaram; status {r.get('por_status', {})}; origem {origens}")
    for alerta in cobertura["alertas"]:
        print(f"[kwai] alerta de cobertura: {alerta}")
    return pacote


if __name__ == "__main__":
    coletar()
