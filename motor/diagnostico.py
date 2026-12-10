"""Diagnóstico das fontes: por que cada conta ou canal entregou ou não entregou itens nesta rodada.

Convenções usadas por todos os coletores:

- Cada conta/canal/perfil monitorado gera um dicionário de diagnóstico (ver `novo_diag`) com `status`, `itens`,
  data do último post e o que foi descartado. Status comuns:
    ok              entregou itens
    ok_limite       entregou itens, mas tudo o que foi lido estava na janela: a fonte publicou mais do que o coletor lê
    inativa         tem posts, mas nenhum dentro da janela
    so_reposts      só reposts de terceiros (descartados)
    sem_texto       publicou na janela, mas sem texto/legenda (descartado)
    vazia           a fonte respondeu sem nenhum post
    nao_encontrada  conta/canal inexistente ou sem página pública
    cota_excedida   a API recusou por cota (YouTube)
    extracao_falhou a página veio, mas o coletor não conseguiu ler os posts dela (Kwai)
    erro            falha de rede, HTTP ou formato (o campo `erro` traz o motivo)
- O pacote de cada coletor traz `saude_fonte`: {"status": "ok" | "degradado" | "falhou", "motivo": ...}. Uma etapa
  que não levantou exceção, mas devolveu dados velhos ou nada, aparece como degradada ou falha em /api/saude.
"""
from __future__ import annotations

import os
import urllib.error
from collections import Counter
from typing import Any

from .comum import iso_utc, limpar_espacos

# Abaixo deste número de contas que entregaram algo, o campo ganha um alerta de cobertura.
MIN_CONTAS_ATIVAS_CAMPO = int(os.environ.get("MIN_CONTAS_ATIVAS_CAMPO", "2") or 2)


def novo_diag(rede: str, conta: str, nome: str, campo: str) -> dict[str, Any]:
    return {
        "rede": rede,
        "conta": conta,
        "nome": nome,
        "campo": campo,
        "status": "erro",
        "itens": 0,
        "lidos": 0,
        "descartados": {},
        "ultimo_post": None,
        "ultimo_post_h": None,
        "http": None,
        "erro": None,
    }


def descartar(diag: dict[str, Any], motivo: str, n: int = 1) -> None:
    diag["descartados"][motivo] = diag["descartados"].get(motivo, 0) + n


def registrar_erro(diag: dict[str, Any], exc: Exception) -> None:
    """Guarda o motivo da falha; para HTTP, o código e o começo da resposta."""
    if isinstance(exc, urllib.error.HTTPError):
        diag["http"] = exc.code
        try:
            corpo = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            corpo = ""
        diag["erro"] = limpar_espacos(f"HTTP {exc.code}: {corpo}", 200)
    else:
        diag["erro"] = limpar_espacos(f"{type(exc).__name__}: {exc}", 200)
    diag["status"] = "erro"


def marcar_ultimo(diag: dict[str, Any], ultimo: Any, ref_agora: Any) -> None:
    if ultimo:
        diag["ultimo_post"] = iso_utc(ultimo)
        diag["ultimo_post_h"] = round((ref_agora - ultimo).total_seconds() / 3600.0, 1)


def status_por_conteudo(diag: dict[str, Any], limite: bool) -> str:
    """Status de uma fonte que respondeu, a partir do que foi lido e descartado."""
    desc = diag["descartados"]
    if diag["itens"]:
        return "ok_limite" if limite else "ok"
    if diag["lidos"] == 0:
        return "vazia"
    if desc.get("sem_texto"):
        return "sem_texto"
    if desc.get("repost") and desc["repost"] == diag["lidos"]:
        return "so_reposts"
    return "inativa"


def separar_pausadas(contas: list[dict[str, Any]], rede: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Divide a lista da config em contas a coletar e contas pausadas (`"ativo": false`).

    As pausadas não são lidas pelo coletor; entram só na contagem da cobertura, para o campo não sumir do resumo, e
    são reconferidas por `ferramentas/revisar_pausadas.py`. `rede` preenche a rede quando a config não traz o campo.
    """
    ativas: list[dict[str, Any]] = []
    pausadas: list[dict[str, Any]] = []
    for c in contas:
        if c.get("ativo", True) is False:
            pausadas.append({"rede": c.get("rede") or rede, "conta": c.get("conta") or c.get("handle"),
                             "campo": c.get("campo") or "", "pausada_em": c.get("pausada_em"),
                             "motivo_pausa": c.get("motivo_pausa")})
        else:
            ativas.append(c)
    return ativas, pausadas


def resumir_cobertura(
    diagnosticos: list[dict[str, Any]],
    minimo_campo: int = MIN_CONTAS_ATIVAS_CAMPO,
    pausadas: list[dict[str, Any]] | None = None,
    **meta: Any,
) -> dict[str, Any]:
    """Resumo por rede e por campo: quantas contas existem, quantas entregaram itens e por que as outras não.

    `pausadas` (de `separar_pausadas`) aparecem à parte: não contam como monitoradas, mas um campo que só tem contas
    pausadas continua no resumo e recebe alerta.
    """
    pausadas = pausadas or []
    por_rede: dict[str, Any] = {}
    alertas: list[str] = []
    for rede in sorted({d["rede"] for d in diagnosticos} | {p["rede"] for p in pausadas}):
        dd = [d for d in diagnosticos if d["rede"] == rede]
        pp = [p for p in pausadas if p["rede"] == rede]
        campos: dict[str, dict[str, int]] = {}
        novo = lambda: {"monitoradas": 0, "entregaram": 0, "itens": 0, "pausadas": 0}  # noqa: E731
        for d in dd:
            c = campos.setdefault(d.get("campo") or "sem_campo", novo())
            c["monitoradas"] += 1
            c["entregaram"] += 1 if d["itens"] else 0
            c["itens"] += d["itens"]
        for p in pp:
            campos.setdefault(p.get("campo") or "sem_campo", novo())["pausadas"] += 1
        for campo, c in sorted(campos.items()):
            if c["entregaram"] < minimo_campo:
                extra = f" ({c['pausadas']} pausadas)" if c["pausadas"] else ""
                alertas.append(
                    f"{rede}: campo '{campo}' com {c['entregaram']} de {c['monitoradas']} contas entregando itens{extra}"
                )
        por_rede[rede] = {
            "monitoradas": len(dd),
            "entregaram": sum(1 for d in dd if d["itens"]),
            "itens": sum(d["itens"] for d in dd),
            "pausadas": len(pp),
            "por_status": dict(Counter(d["status"] for d in dd).most_common()),
            "por_campo": campos,
        }
    return {**meta, "minimo_contas_por_campo": minimo_campo, "por_rede": por_rede, "alertas": alertas}


def saude_por_diagnostico(diagnosticos: list[dict[str, Any]], rede: str) -> dict[str, Any]:
    """Saúde da fonte inteira a partir das contas: falha se nenhuma entregou e houve erro; degradada com erros/cota."""
    total = len(diagnosticos)
    entregaram = sum(1 for d in diagnosticos if d["itens"])
    erros = Counter(d["status"] for d in diagnosticos if d["status"] in ("erro", "cota_excedida", "extracao_falhou"))
    n_erros = sum(erros.values())
    if total and not entregaram and n_erros:
        return {"status": "falhou", "motivo": f"{rede}: nenhuma conta entregou itens; {dict(erros)}"}
    if erros.get("cota_excedida"):
        return {"status": "degradado", "motivo": f"{rede}: cota excedida em {erros['cota_excedida']} de {total} contas"}
    if total and n_erros / total >= 0.2:
        return {"status": "degradado", "motivo": f"{rede}: {n_erros} de {total} contas com erro; {dict(erros)}"}
    return {"status": "ok", "motivo": None}
