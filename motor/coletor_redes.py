"""Coletor autoral de redes abertas: Bluesky (ATProto API pública) e Telegram (canais web públicos)."""
from __future__ import annotations

import html
import os
import re
import urllib.error
import urllib.parse
from collections import Counter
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
BSKY_LIMITE = 15
TG_ULTIMOS_BLOCOS = 18
# Versão da regra de coleta: muda quando a coleta passa a trazer outro volume (paginação, filtros),
# para a série histórica saber onde a comparação entre rodadas deixa de valer.
VERSAO_COLETOR = 1
# Abaixo deste número de contas que entregaram algo, o campo ganha um alerta de cobertura.
MIN_CONTAS_ATIVAS_CAMPO = int(os.environ.get("MIN_CONTAS_ATIVAS_CAMPO", "2") or 2)

# Status por conta (o motivo de cada conta entregar ou não entregar itens):
#   ok              entregou itens
#   ok_limite       entregou itens, mas o que foi lido estava todo na janela: a conta publicou mais do que o coletor lê
#   inativa         tem posts próprios, mas nenhum nas últimas JANELA_HORAS
#   so_reposts      o que foi lido eram só reposts de terceiros
#   sem_texto       publicou na janela, mas só mídia sem texto (descartada)
#   vazia           a fonte respondeu sem nenhum post
#   nao_encontrada  perfil inexistente (Bluesky) ou canal sem prévia pública (Telegram)
#   erro            falha de rede, HTTP ou formato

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


def _diag(ator: dict[str, str], rede: str) -> dict[str, Any]:
    return {
        "rede": rede,
        "conta": ator.get("conta", ""),
        "nome": ator.get("nome", ""),
        "campo": ator.get("campo", ""),
        "status": "erro",
        "itens": 0,
        "lidos": 0,
        "descartados": {"repost": 0, "fora_janela": 0, "sem_texto": 0},
        "ultimo_post": None,
        "ultimo_post_h": None,
        "http": None,
        "erro": None,
    }


def _registrar_erro(diag: dict[str, Any], exc: Exception) -> None:
    if isinstance(exc, urllib.error.HTTPError):
        diag["http"] = exc.code
        try:
            corpo = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            corpo = ""
        diag["erro"] = limpar_espacos(f"HTTP {exc.code}: {corpo}", 160)
    else:
        diag["erro"] = limpar_espacos(f"{type(exc).__name__}: {exc}", 160)
    diag["status"] = "erro"


def _fechar_diag(diag: dict[str, Any], itens: list[dict[str, Any]], ultimo: Any, ref_agora: Any, limite: bool) -> None:
    diag["itens"] = len(itens)
    if ultimo:
        diag["ultimo_post"] = iso_utc(ultimo)
        diag["ultimo_post_h"] = round((ref_agora - ultimo).total_seconds() / 3600.0, 1)
    desc = diag["descartados"]
    if itens:
        diag["status"] = "ok_limite" if limite else "ok"
    elif diag["lidos"] == 0:
        diag["status"] = "vazia"
    elif desc["sem_texto"]:
        diag["status"] = "sem_texto"
    elif desc["repost"] == diag["lidos"]:
        diag["status"] = "so_reposts"
    else:
        diag["status"] = "inativa"


def _coletar_bluesky(ator: dict[str, str], corte_dt: Any, ref_agora: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    conta = ator["conta"]
    diag = _diag(ator, "Bluesky")
    qs = urllib.parse.urlencode({"actor": conta, "limit": BSKY_LIMITE, "filter": "posts_no_replies"})
    try:
        dados = http_json(f"{BSKY_API}?{qs}", timeout=12.0, tentativas=2)
    except Exception as exc:  # noqa: BLE001
        _registrar_erro(diag, exc)
        if diag["http"] == 400 and "not found" in (diag["erro"] or "").lower():
            diag["status"] = "nao_encontrada"
        return [], diag

    feed = dados.get("feed") or []
    diag["lidos"] = len(feed)
    saida: list[dict[str, Any]] = []
    ultimo = None
    dt_mais_antigo = None
    for entrada in feed:
        post = entrada.get("post") or {}
        rec = post.get("record") or {}
        dt_pub = parse_iso_utc(str(rec.get("createdAt") or post.get("indexedAt") or ""))
        # O feed é ordenado pelo momento em que o item entrou nele: num repost, é a data do repost, não a do post original
        motivo = entrada.get("reason") or {}
        dt_feed = parse_iso_utc(str(motivo.get("indexedAt") or "")) if motivo else dt_pub
        if dt_feed and (dt_mais_antigo is None or dt_feed < dt_mais_antigo):
            dt_mais_antigo = dt_feed
        # Ignora reposts de terceiros para medir apenas a voz do próprio canal
        if entrada.get("reason"):
            diag["descartados"]["repost"] += 1
            continue
        if dt_pub and (ultimo is None or dt_pub > ultimo):
            ultimo = dt_pub
        if not dt_pub or dt_pub < corte_dt:
            diag["descartados"]["fora_janela"] += 1
            continue

        # Texto principal + título de card externo se houver
        partes_txt = [str(rec.get("text") or "")]
        embed = post.get("embed") or {}
        ext = embed.get("external") or (embed.get("media") or {}).get("external") or {}
        if ext.get("title"):
            partes_txt.append(str(ext["title"]))
        texto = limpar_espacos(" — ".join(p for p in partes_txt if p.strip()), 320)
        if not texto:
            diag["descartados"]["sem_texto"] += 1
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
    # Página cheia e o post mais antigo dela ainda dentro da janela: a conta publicou mais do que o coletor lê.
    limite = len(feed) >= BSKY_LIMITE and dt_mais_antigo is not None and dt_mais_antigo >= corte_dt
    _fechar_diag(diag, saida, ultimo, ref_agora, limite)
    return saida, diag


def _coletar_telegram(ator: dict[str, str], corte_dt: Any, ref_agora: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    conta = ator["conta"].lstrip("@")
    diag = _diag(ator, "Telegram")
    try:
        pagina = http_texto(f"https://t.me/s/{conta}", timeout=14.0, tentativas=2)
    except Exception as exc:  # noqa: BLE001
        _registrar_erro(diag, exc)
        return [], diag

    blocos = pagina.split("tgme_widget_message_wrap")[1:]
    if not blocos and "tgme_channel_info" not in pagina:
        # O Telegram devolve a página de convite (sem /s/) quando o canal não existe ou não tem prévia pública
        diag["status"] = "nao_encontrada"
        return [], diag

    achadas = (_RE_TG_DATA.search(b) for b in blocos)
    datas_pagina = [d for d in (parse_iso_utc(m.group(1)) for m in achadas if m) if d]
    ultimo = max(datas_pagina) if datas_pagina else None
    lidos = blocos[-TG_ULTIMOS_BLOCOS:]
    diag["lidos"] = len(lidos)
    saida: list[dict[str, Any]] = []
    for b in lidos:
        m_post = _RE_TG_POST.search(b)
        m_data = _RE_TG_DATA.search(b)
        if not m_post or not m_data:
            diag["descartados"]["fora_janela"] += 1
            continue
        dt_pub = parse_iso_utc(m_data.group(1))
        if not dt_pub or dt_pub < corte_dt:
            diag["descartados"]["fora_janela"] += 1
            continue
        m_txt = _RE_TG_TEXTO.search(b)
        if not m_txt:
            diag["descartados"]["sem_texto"] += 1
            continue
        bruto = re.sub(r"<br\s*/?>", " ", m_txt.group(1), flags=re.I)
        limpo = limpar_espacos(html.unescape(_RE_TAGS.sub(" ", bruto)), 320)
        if not limpo:
            diag["descartados"]["sem_texto"] += 1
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
    # A prévia pública mostra só as mensagens mais recentes: se a mais antiga da página ainda está na janela,
    # o canal publicou mais do que o coletor consegue ver.
    limite = bool(datas_pagina) and min(datas_pagina) >= corte_dt
    _fechar_diag(diag, saida, ultimo, ref_agora, limite)
    return saida, diag


def resumir_cobertura(diagnosticos: list[dict[str, Any]], minimo_campo: int = MIN_CONTAS_ATIVAS_CAMPO) -> dict[str, Any]:
    """Resumo por rede e por campo: quantas contas existem, quantas entregaram itens e por que as outras não."""
    por_rede: dict[str, Any] = {}
    alertas: list[str] = []
    for rede in sorted({d["rede"] for d in diagnosticos}):
        dd = [d for d in diagnosticos if d["rede"] == rede]
        campos: dict[str, dict[str, int]] = {}
        for d in dd:
            c = campos.setdefault(d.get("campo") or "sem_campo", {"monitoradas": 0, "entregaram": 0, "itens": 0})
            c["monitoradas"] += 1
            c["entregaram"] += 1 if d["itens"] else 0
            c["itens"] += d["itens"]
        for campo, c in sorted(campos.items()):
            if c["entregaram"] < minimo_campo:
                alertas.append(f"{rede}: campo '{campo}' com {c['entregaram']} de {c['monitoradas']} contas entregando itens")
        por_rede[rede] = {
            "monitoradas": len(dd),
            "entregaram": sum(1 for d in dd if d["itens"]),
            "itens": sum(d["itens"] for d in dd),
            "por_status": dict(Counter(d["status"] for d in dd).most_common()),
            "por_campo": campos,
        }
    return {
        "janela_horas": JANELA_HORAS,
        "versao_coletor": VERSAO_COLETOR,
        "minimo_contas_por_campo": minimo_campo,
        "por_rede": por_rede,
        "alertas": alertas,
    }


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

        diagnosticos: list[dict[str, Any]] = []
        for fut in as_completed(futuros):
            rede_nome = futuros[fut]
            res, diag = fut.result()
            diagnosticos.append(diag)
            if res:
                contas_ativas[rede_nome] += 1
                itens.extend(res)

    itens.sort(key=lambda x: x["publicado_em"], reverse=True)
    diagnosticos.sort(key=lambda d: (d["rede"], d["status"], d["nome"] or ""))
    cobertura = resumir_cobertura(diagnosticos)
    pacote = {
        "gerado_em": iso_utc(ref),
        "ativo": True,
        "contas_monitoradas": len(contas),
        "contas_ativas_72h": contas_ativas,
        "cobertura": cobertura,
        "diagnostico_contas": diagnosticos,
        "itens": itens,
    }
    gravar_json(arq_saida, pacote)
    n_bsky = sum(1 for x in itens if x["rede"] == "Bluesky")
    n_tg = sum(1 for x in itens if x["rede"] == "Telegram")
    print(f"[redes] Bluesky={n_bsky} ({contas_ativas['Bluesky']} contas), Telegram={n_tg} ({contas_ativas['Telegram']} canais).")
    for rede, r in cobertura["por_rede"].items():
        print(f"[redes] {rede}: {r['entregaram']}/{r['monitoradas']} contas entregaram; status {r['por_status']}")
    for alerta in cobertura["alertas"]:
        print(f"[redes] alerta de cobertura: {alerta}")
    return pacote


if __name__ == "__main__":
    coletar()
