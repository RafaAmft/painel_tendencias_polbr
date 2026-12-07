"""Orquestrador autoral do ciclo de 3h: executa coletores com isolamento de falhas, consolida saídas e grava saúde."""
from __future__ import annotations

import argparse
import json
import time
from typing import Any, Callable

from . import (
    coletor_kwai,
    coletor_mercado,
    coletor_redes,
    coletor_sinais,
    coletor_tiktok,
    coletor_youtube,
    consolidador,
)
from .comum import PASTA_SAIDA, agora_utc, gravar_json, iso_utc


def _executar_etapa(nome: str, fn: Callable[[], dict[str, Any]], pacotes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Roda um coletor isolando falhas. Guarda o pacote devolvido em `pacotes[nome]`."""
    t0 = time.monotonic()
    print(f"\n=== Etapa: {nome} ===")
    try:
        res = fn() or {}
        pacotes[nome] = res
        dur = round(time.monotonic() - t0, 2)
        qtd = len(res.get("itens") or res.get("indicadores") or res.get("google_trends") or [])
        etapa = {
            "etapa": nome,
            "ok": True,
            "ativo": bool(res.get("ativo", True)),
            "duracao_s": dur,
            "itens": qtd,
        }
        # A etapa terminou sem exceção, mas a fonte pode ter falhado por dentro (ver motor/diagnostico.py)
        saude = res.get("saude_fonte")
        if saude:
            etapa["fonte"] = saude.get("status")
            if saude.get("motivo"):
                etapa["fonte_motivo"] = saude["motivo"]
                print(f"[rodar_ciclo] {nome}: fonte {saude.get('status')} ({saude['motivo']})")
        return etapa
    except Exception as exc:  # noqa: BLE001
        dur = round(time.monotonic() - t0, 2)
        erro_txt = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"[rodar_ciclo] erro isolado em {nome}: {erro_txt}")
        return {
            "etapa": nome,
            "ok": False,
            "ativo": False,
            "fonte": "falhou",
            "duracao_s": dur,
            "itens": 0,
            "erro": erro_txt,
        }


# Fontes com diagnóstico por conta (cobertura + diagnostico_contas no pacote do coletor)
FONTES_POR_CONTA = ("youtube", "kwai", "redes")


def _cobertura_fontes(pacotes: dict[str, dict[str, Any]], inicio_ciclo: Any) -> dict[str, Any]:
    """Cobertura e diagnóstico por conta de cada fonte, só do que foi coletado nesta rodada."""
    saida: dict[str, Any] = {}
    for fonte in FONTES_POR_CONTA:
        pacote = pacotes.get(fonte) or {}
        # Um pacote reaproveitado de rodada anterior (ex.: YouTube sem chave) não descreve esta rodada
        if not pacote.get("cobertura") or (pacote.get("gerado_em") or "") < iso_utc(inicio_ciclo):
            continue
        saida[fonte] = {"cobertura": pacote["cobertura"], "diagnostico_contas": pacote.get("diagnostico_contas") or []}
    tiktok = (pacotes.get("tiktok") or {}).get("diagnostico_fonte")
    if tiktok:
        saida["tiktok"] = {"diagnostico_fonte": tiktok}
    return saida


def _cobertura_compacta(cobertura: dict[str, Any] | None) -> dict[str, Any] | None:
    """Só os números, para o histórico de rodadas ficar enxuto."""
    if not cobertura:
        return None
    return {
        "versao_coletor": cobertura.get("versao_coletor"),
        "por_rede": {
            rede: {k: r[k] for k in ("monitoradas", "entregaram", "itens", "por_status")}
            | {"entregaram_por_campo": {c: v["entregaram"] for c, v in r["por_campo"].items()}}
            for rede, r in (cobertura.get("por_rede") or {}).items()
        },
        "alertas": len(cobertura.get("alertas") or []),
    }


def executar_ciclo(pular_kwai: bool = False, forcar_tiktok: bool = False) -> dict[str, Any]:
    inicio_ciclo = agora_utc()
    t0_total = time.monotonic()

    lista_coletores: list[tuple[str, Callable[[], dict[str, Any]]]] = [
        ("youtube", coletor_youtube.coletar),
        ("sinais", coletor_sinais.coletar),
        ("redes", coletor_redes.coletar),
        ("mercado", coletor_mercado.coletar),
        ("tiktok", lambda: coletor_tiktok.coletar(forcar=forcar_tiktok)),
    ]
    if not pular_kwai:
        lista_coletores.insert(2, ("kwai", coletor_kwai.coletar))

    pacotes: dict[str, dict[str, Any]] = {}
    etapas = [_executar_etapa(nome, fn, pacotes) for nome, fn in lista_coletores]

    t0_cons = time.monotonic()
    quadro = consolidador.consolidar(etapas_execucao=etapas)
    etapas.append({
        "etapa": "consolidador",
        "ok": True,
        "ativo": True,
        "duracao_s": round(time.monotonic() - t0_cons, 2),
        "itens": len(quadro.get("assuntos") or []),
    })

    fim_ciclo = agora_utc()
    cobertura = _cobertura_fontes(pacotes, inicio_ciclo)
    cobertura_redes = (cobertura.get("redes") or {}).get("cobertura")
    diagnostico_redes = (cobertura.get("redes") or {}).get("diagnostico_contas") or []
    alertas_cobertura = [a for f in cobertura.values() for a in ((f.get("cobertura") or {}).get("alertas") or [])]
    fontes_com_problema = [e["etapa"] for e in etapas if e.get("fonte") in ("degradado", "falhou")]
    registro_rodada = {
        "iniciado_em": iso_utc(inicio_ciclo),
        "concluido_em": iso_utc(fim_ciclo),
        "duracao_total_s": round(time.monotonic() - t0_total, 2),
        "etapas_ok": sum(1 for e in etapas if e["ok"]),
        "etapas_total": len(etapas),
        "volumes": quadro["meta"]["volumes"],
        "classificador": quadro["meta"]["classificador"],
        "etapas": etapas,
        "fontes_com_problema": fontes_com_problema,
        "cobertura_redes": _cobertura_compacta(cobertura_redes),
        "cobertura_fontes": {
            f: (_cobertura_compacta(v.get("cobertura")) if v.get("cobertura") else {
                k: v["diagnostico_fonte"].get(k) for k in ("origem", "idade_dados_h", "itens", "itens_fora_janela_agora", "http")
            })
            for f, v in cobertura.items()
        },
    }

    # Mantém histórico enxuto em rodadas.jsonl (últimas 240 rodadas ≈ 30 dias em ritmo de 3h)
    arq_rodadas = PASTA_SAIDA / "rodadas.jsonl"
    arq_rodadas.parent.mkdir(parents=True, exist_ok=True)
    historico: list[dict[str, Any]] = []
    if arq_rodadas.exists():
        for linha in arq_rodadas.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if not linha:
                continue
            try:
                historico.append(json.loads(linha))
            except ValueError:
                continue
    historico.append(registro_rodada)
    historico = historico[-240:]
    arq_rodadas.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in historico) + "\n",
        encoding="utf-8",
    )

    saude = {
        # Antes, uma etapa quebrada ainda contava como "ok"; agora qualquer etapa ou fonte com problema degrada a rodada
        "status": "ok" if registro_rodada["etapas_ok"] == len(etapas) and not fontes_com_problema else "degradado",
        "fontes_com_problema": [
            {"etapa": e["etapa"], "fonte": e.get("fonte"), "motivo": e.get("fonte_motivo") or e.get("erro")}
            for e in etapas if e.get("fonte") in ("degradado", "falhou")
        ],
        "ultima_rodada": registro_rodada,
        "historico_recente": historico[-16:],
        # Por que cada conta de Bluesky/Telegram entregou ou não itens nesta rodada (ver coletor_redes.py)
        "cobertura_redes": cobertura_redes,
        "alertas_cobertura": alertas_cobertura,
        "diagnostico_contas_redes": diagnostico_redes,
        # Todas as fontes: {fonte: {cobertura, diagnostico_contas}} e, para o TikTok, {diagnostico_fonte}
        "cobertura_fontes": cobertura,
    }
    gravar_json(PASTA_SAIDA / "saude.json", saude, indent=2)
    print(f"\n=== Ciclo concluído em {registro_rodada['duracao_total_s']}s ({registro_rodada['etapas_ok']}/{len(etapas)} etapas OK) ===")
    for f in saude["fontes_com_problema"]:
        print(f"[rodar_ciclo] fonte com problema: {f['etapa']} ({f['fonte']}): {f['motivo']}")
    return saude


def main() -> None:
    parser = argparse.ArgumentParser(description="Executa um ciclo completo do Painel de Tendências PolBR.")
    parser.add_argument("--pular-kwai", action="store_true", help="Pula raspagem de perfis do Kwai (útil em testes rápidos).")
    parser.add_argument("--forcar-tiktok", action="store_true", help="Ignora o intervalo de horas do TikTok na Apify.")
    args = parser.parse_args()
    executar_ciclo(pular_kwai=args.pular_kwai, forcar_tiktok=args.forcar_tiktok)


if __name__ == "__main__":
    main()
