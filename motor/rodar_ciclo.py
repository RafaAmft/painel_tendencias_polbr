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
from .comum import PASTA_COLETA, PASTA_SAIDA, agora_utc, gravar_json, iso_utc, ler_json


def _executar_etapa(nome: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    t0 = time.monotonic()
    print(f"\n=== Etapa: {nome} ===")
    try:
        res = fn() or {}
        dur = round(time.monotonic() - t0, 2)
        qtd = len(res.get("itens") or res.get("indicadores") or res.get("google_trends") or [])
        return {
            "etapa": nome,
            "ok": True,
            "ativo": bool(res.get("ativo", True)),
            "duracao_s": dur,
            "itens": qtd,
        }
    except Exception as exc:  # noqa: BLE001
        dur = round(time.monotonic() - t0, 2)
        erro_txt = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"[rodar_ciclo] erro isolado em {nome}: {erro_txt}")
        return {
            "etapa": nome,
            "ok": False,
            "ativo": False,
            "duracao_s": dur,
            "itens": 0,
            "erro": erro_txt,
        }


def _cobertura_redes(inicio_ciclo: Any) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Lê o diagnóstico por conta que o coletor de redes gravou nesta rodada (None se a etapa falhou)."""
    pacote = ler_json(PASTA_COLETA / "redes.json") or {}
    # Um redes.json de rodada anterior não descreve esta rodada
    if (pacote.get("gerado_em") or "") < iso_utc(inicio_ciclo):
        return None, []
    return pacote.get("cobertura"), pacote.get("diagnostico_contas") or []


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

    etapas = [_executar_etapa(nome, fn) for nome, fn in lista_coletores]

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
    cobertura_redes, diagnostico_redes = _cobertura_redes(inicio_ciclo)
    registro_rodada = {
        "iniciado_em": iso_utc(inicio_ciclo),
        "concluido_em": iso_utc(fim_ciclo),
        "duracao_total_s": round(time.monotonic() - t0_total, 2),
        "etapas_ok": sum(1 for e in etapas if e["ok"]),
        "etapas_total": len(etapas),
        "volumes": quadro["meta"]["volumes"],
        "classificador": quadro["meta"]["classificador"],
        "etapas": etapas,
        "cobertura_redes": _cobertura_compacta(cobertura_redes),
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
        "status": "ok" if registro_rodada["etapas_ok"] >= len(etapas) - 1 else "degradado",
        "ultima_rodada": registro_rodada,
        "historico_recente": historico[-16:],
        # Por que cada conta de Bluesky/Telegram entregou ou não itens nesta rodada (ver coletor_redes.py)
        "cobertura_redes": cobertura_redes,
        "alertas_cobertura": (cobertura_redes or {}).get("alertas") or [],
        "diagnostico_contas_redes": diagnostico_redes,
    }
    gravar_json(PASTA_SAIDA / "saude.json", saude, indent=2)
    print(f"\n=== Ciclo concluído em {registro_rodada['duracao_total_s']}s ({registro_rodada['etapas_ok']}/{len(etapas)} etapas OK) ===")
    return saude


def main() -> None:
    parser = argparse.ArgumentParser(description="Executa um ciclo completo do Painel de Tendências PolBR.")
    parser.add_argument("--pular-kwai", action="store_true", help="Pula raspagem de perfis do Kwai (útil em testes rápidos).")
    parser.add_argument("--forcar-tiktok", action="store_true", help="Ignora o intervalo de horas do TikTok na Apify.")
    args = parser.parse_args()
    executar_ciclo(pular_kwai=args.pular_kwai, forcar_tiktok=args.forcar_tiktok)


if __name__ == "__main__":
    main()
