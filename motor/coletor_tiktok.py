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
from .diagnostico import registrar_erro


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


def _diagnostico_reaproveitado(anterior: dict[str, Any], ref: datetime, janela_h: int, origem: str) -> dict[str, Any]:
    """Quanto dos dados reaproveitados ainda está na janela, medido agora (o consolidador não filtra por data)."""
    itens = anterior.get("itens") or []
    corte = ref - timedelta(hours=janela_h)
    fora = sum(1 for it in itens if (parse_iso_utc(str(it.get("publicado_em") or "")) or corte) < corte)
    dados_de = parse_iso_utc(str(anterior.get("ultima_chamada_apify") or anterior.get("gerado_em") or ""))
    return {
        "origem": origem,
        "dados_de": iso_utc(dados_de) if dados_de else None,
        "idade_dados_h": round((ref - dados_de).total_seconds() / 3600.0, 1) if dados_de else None,
        "itens": len(itens),
        "itens_fora_janela_agora": fora,
        "itens_campo_padrao": anterior.get("diagnostico_fonte", {}).get("itens_campo_padrao"),
        "erro": None,
        "http": None,
    }


def _saude_reaproveitado(diag: dict[str, Any], motivo: str) -> dict[str, Any]:
    if diag["itens"] and diag["itens_fora_janela_agora"] >= diag["itens"]:
        return {"status": "falhou", "motivo": f"{motivo}; todos os {diag['itens']} vídeos reaproveitados estão fora da janela"}
    return {"status": "degradado", "motivo": f"{motivo}; dados de {diag['idade_dados_h']} h atrás"}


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
            diag = _diagnostico_reaproveitado(anterior, ref, janela_h, "cache_sem_token")
            return {**anterior, "diagnostico_fonte": diag, "saude_fonte": _saude_reaproveitado(diag, "APIFY_TOKEN ausente")}
        vazio = {"gerado_em": iso_utc(ref), "ativo": False, "motivo": "sem_apify_token", "itens": [],
                 "saude_fonte": {"status": "falhou", "motivo": "APIFY_TOKEN ausente"}}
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
                diag = _diagnostico_reaproveitado(anterior, ref, janela_h, "cache_intervalo")
                if diag["itens_fora_janela_agora"]:
                    print(f"[tiktok] {diag['itens_fora_janela_agora']} de {diag['itens']} vídeos em cache já passaram da janela de {janela_h} h")
                saude = (
                    {"status": "ok", "motivo": None}
                    if diag["itens_fora_janela_agora"] < diag["itens"]
                    else {"status": "degradado", "motivo": f"todos os vídeos em cache passaram da janela de {janela_h} h"}
                )
                return {**anterior, "diagnostico_fonte": diag, "saude_fonte": saude}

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
        erro: dict[str, Any] = {}
        registrar_erro(erro, exc)
        if anterior:
            diag = _diagnostico_reaproveitado(anterior, ref, janela_h, "cache_apos_erro")
            diag["erro"], diag["http"] = erro.get("erro"), erro.get("http")
            print(f"[tiktok] reaproveitando a coleta de {diag['dados_de']}: {diag['itens_fora_janela_agora']} de {diag['itens']} vídeos fora da janela")
            return {**anterior, "diagnostico_fonte": diag, "saude_fonte": _saude_reaproveitado(diag, f"Apify falhou ({erro.get('erro')})")}
        vazio = {"gerado_em": iso_utc(ref), "ativo": False, "motivo": "erro_apify", "itens": [],
                 "diagnostico_fonte": {"origem": None, "itens": 0, "erro": erro.get("erro"), "http": erro.get("http")},
                 "saude_fonte": {"status": "falhou", "motivo": f"Apify falhou ({erro.get('erro')})"}}
        gravar_json(arq_saida, vazio)
        return vazio

    corte = ref - timedelta(hours=janela_h)
    itens: list[dict[str, Any]] = []
    vistos: set[str] = set()
    linhas = brutos if isinstance(brutos, list) else []
    descartados = {"invalido": 0, "duplicado": 0, "fora_janela": 0, "sem_texto": 0}
    campo_padrao = 0

    for row in linhas:
        if not isinstance(row, dict):
            descartados["invalido"] += 1
            continue
        vid = str(row.get("id") or "").strip()
        dt_pub = _extrair_dt_tiktok(row)
        if not vid or not dt_pub:
            descartados["invalido"] += 1
            continue
        if vid in vistos:
            descartados["duplicado"] += 1
            continue
        if dt_pub < corte:
            descartados["fora_janela"] += 1
            continue
        texto = limpar_espacos(row.get("text") or "", 280)
        if not texto:
            descartados["sem_texto"] += 1
            continue
        vistos.add(vid)
        autor = row.get("authorMeta") or {}
        conta = str(autor.get("name") or row.get("author") or "").strip().lstrip("@")
        nome_canal = str(autor.get("nickName") or conta or "TikTok").strip()
        campo = perfis_campo.get(conta.lower(), "veiculos")
        if conta.lower() not in perfis_campo:
            campo_padrao += 1  # campo "veiculos" por falta de cadastro do autor, não por classificação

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
    diag = {
        "origem": "apify",
        "dados_de": iso_utc(ref),
        "idade_dados_h": 0.0,
        "lidos": len(linhas),
        "itens": len(itens),
        "itens_fora_janela_agora": 0,
        "descartados": descartados,
        "itens_campo_padrao": campo_padrao,
        "erro": None,
        "http": None,
    }
    if not isinstance(brutos, list):
        saude = {"status": "falhou", "motivo": f"Apify devolveu {type(brutos).__name__}, não uma lista"}
    elif not itens:
        saude = {"status": "degradado", "motivo": f"Apify devolveu {len(linhas)} linhas e nenhum vídeo passou nos filtros; {descartados}"}
    else:
        saude = {"status": "ok", "motivo": None}
    pacote = {
        "gerado_em": iso_utc(ref),
        "ultima_chamada_apify": iso_utc(ref),
        "ativo": True,
        "actor": actor,
        "intervalo_h": intervalo_h,
        "diagnostico_fonte": diag,
        "saude_fonte": saude,
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    print(f"[tiktok] {len(itens)} vídeos coletados via Apify ({actor}).")
    print(f"[tiktok] {len(linhas)} linhas lidas; descartados {descartados}; {campo_padrao} vídeos com campo 'veiculos' por falta de cadastro do autor")
    return pacote


if __name__ == "__main__":
    coletar(forcar="--forcar" in sys.argv)
