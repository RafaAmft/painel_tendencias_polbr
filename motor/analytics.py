"""Motor paralelo de Inteligência & Analytics Acadêmico (/analytics/ e polbr/analytics.json).

Implementa as 5 metodologias validadas no Experimento 02 sem alterar o Quadro v1 (/):
1. Overperforming Score causal por conta (média aparada + prior hierárquico m0=3 + piso k por rede).
2. Pool da LLM com teto paritário 20x20 (piso >= 0,75x) e teto estrito de 1 item por conta.
3. Suavização Bayesiana Empírica (alpha=25) e inclinação Esq-Dir (log-odds suavizado) nos Atores.
4. Detector de Pontos Cegos (Ground News Blindspots) e Índice de Foco/Entropia (CAP).
5. Detecção de Explosões Temporais (Kleinberg / Z-score móvel 36h-48h) e Série Temporal para Lead-Lag.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .classificador import MODELO_GEMINI_PADRAO
from .comum import (
    CAMPOS_ORDEM,
    PASTA_DADOS,
    PASTA_SAIDA,
    gravar_json,
    iso_utc,
    ler_json,
    limpar_espacos,
)

PASTA_SEMENTE = PASTA_DADOS / "semente"

PISO_K_REDE = {
    "YouTube": 250.0,
    "Kwai": 80.0,
    "TikTok": 80.0,
    "Telegram": 80.0,
    "Bluesky": 15.0,
}
PRIOR_M0 = 3.0
PISO_OVER_POOL = 0.75
ALPHA_BAYES_ATORES = 25.0
MAX_POSTS_HISTORICO_CONTA = 40
MAX_RODADAS_SERIE = 240

INSTRUCAO_ASSUNTOS_V2 = """Você é o editor-chefe de um observatório científico e apartidário da agenda pública brasileira.
Receberá ~95 itens pré-selecionados com paridade estrita entre campos e no máximo 1 publicação por canal.
Cada item traz `id`, `campo` (`esquerda`, `direita`, `centro`, `instituicao`, `veiculos` ou `sinal_aberto`), `rede`, `over` (quantas vezes superou a média normal do próprio canal) e `texto`.

Agrupe os acontecimentos e embates concretos mais relevantes em **6 a 9 "Assuntos do Dia"**:
- **CRUZE OS CAMPOS:** conecte a notícia factual às reações, defesas e críticas de `esquerda`, `direita` e `centro` sobre o mesmo episódio para revelar o contraste narrativo!
- `assunto`: título claro e específico do episódio ou embate (4 a 10 palavras).
- `resumo`: 1 frase neutra descrevendo o fato em disputa (máx. 145 caracteres).
- `pauta`: chave principal dentre: economia_fiscal, trabalho, seguranca_justica, clima_desastres, politica_institucional, educacao, saude_publica, costumes_redes, externa, desinformacao.
- `ids`: lista de inteiros dos itens de entrada que pertencem a este assunto (mínimo 2 IDs; ignore itens isolados ou sem fato claro).
- `enquadramentos`: síntese de 1 frase (máx. 135 caracteres cada) de COMO cada campo presente nos `ids` narra este episódio (use "" para campos ausentes nos `ids`):
  - `esquerda`: argumento central nos itens com `campo="esquerda"` (ou "").
  - `direita`: argumento central nos itens com `campo="direita"` (ou "").
  - `centro`: posicionamento nos itens com `campo="centro"` (ou "").
  - `imprensa_institucional`: registro factual nos itens com `campo="veiculos"` ou `"instituicao"` (ou "").
- Retorne SOMENTE um JSON array válido: [{"assunto": "...", "resumo": "...", "pauta": "...", "ids": [0, 5, 14], "enquadramentos": {"esquerda": "...", "direita": "...", "centro": "", "imprensa_institucional": "..."}}]"""


def _metrica_bruta_rede(it: dict[str, Any]) -> float:
    if it.get("rede") == "Bluesky":
        return float(it.get("likes") or 0)
    return float(it.get("vph") or 0)


def _fmt_metrica_humana(it: dict[str, Any]) -> str:
    rede = it.get("rede") or ""
    if rede in ("YouTube", "Kwai", "TikTok") and int(it.get("vph") or 0) > 0:
        return f"{int(it['vph']):,}/h".replace(",", ".")
    if rede == "Telegram" and int(it.get("views") or 0) > 0:
        return f"{int(it['views']):,} views".replace(",", ".")
    if rede == "Bluesky":
        return f"{int(it.get('likes') or 0):,} ♥".replace(",", ".")
    return str(it.get("volume") or it.get("veiculo") or "")


def media_aparada(valores: list[float]) -> float:
    if not valores:
        return 0.0
    ordenados = sorted(valores)
    n = len(ordenados)
    if n < 4:
        return float(statistics.median(ordenados))
    corte = max(1, n // 4)
    miolo = ordenados[corte : n - corte]
    return float(sum(miolo) / len(miolo)) if miolo else float(statistics.median(ordenados))


def _carregar_estado_baselines(pasta_saida: Path) -> dict[str, Any]:
    arq_saida = pasta_saida / "baselines_canais.json"
    atual = ler_json(arq_saida)
    if isinstance(atual, dict) and isinstance(atual.get("contas"), dict):
        return atual
    semente = ler_json(PASTA_SEMENTE / "baselines_iniciais.json")
    if isinstance(semente, dict) and isinstance(semente.get("contas"), dict):
        return semente
    return {"atualizado_em": "", "contas": {}}


def _atualizar_e_pontuar_itens(
    midias: list[dict[str, Any]],
    iso_agora: str,
    pasta_saida: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    estado = _carregar_estado_baselines(pasta_saida)
    contas_db: dict[str, dict[str, Any]] = estado["contas"]

    for it in midias:
        rede = str(it.get("rede") or "")
        conta = str(it.get("conta") or it.get("canal") or "").strip()
        if not rede or not conta:
            continue
        chave = f"{rede}|{conta}"
        val = _metrica_bruta_rede(it)
        reg = contas_db.setdefault(
            chave,
            {"campo": it.get("campo") or "veiculos", "canal": it.get("canal") or conta, "posts": {}},
        )
        reg["campo"] = it.get("campo") or reg.get("campo") or "veiculos"
        reg["canal"] = it.get("canal") or reg.get("canal") or conta
        pid = str(it.get("id") or "")[-24:]
        if pid and val > float(reg["posts"].get(pid, -1.0)):
            reg["posts"][pid] = round(val, 1)
        if len(reg["posts"]) > MAX_POSTS_HISTORICO_CONTA:
            antigos = list(reg["posts"].keys())[:-MAX_POSTS_HISTORICO_CONTA]
            for k_ant in antigos:
                del reg["posts"][k_ant]

    base_conta: dict[str, tuple[float, int]] = {}
    grupos_vals: dict[tuple[str, str], list[float]] = defaultdict(list)

    for chave, reg in contas_db.items():
        rede = chave.split("|", 1)[0]
        vals = [float(v) for v in (reg.get("posts") or {}).values()]
        if not vals:
            continue
        med = media_aparada(vals)
        base_conta[chave] = (med, len(vals))
        grupos_vals[(rede, reg.get("campo") or "veiculos")].append(med)

    mediana_grupo = {
        rc: float(statistics.median(vs)) if vs else 50.0
        for rc, vs in grupos_vals.items()
    }

    enriquecidos: list[dict[str, Any]] = []
    for it in midias:
        rede = str(it.get("rede") or "")
        conta = str(it.get("conta") or it.get("canal") or "").strip()
        chave = f"{rede}|{conta}"
        med_c, n_hist = base_conta.get(chave, (0.0, 0))
        campo = it.get("campo") if it.get("campo") in CAMPOS_ORDEM else "veiculos"
        prior_g = mediana_grupo.get((rede, campo), 50.0)
        baseline_suave = (n_hist * med_c + PRIOR_M0 * prior_g) / (n_hist + PRIOR_M0)
        k = PISO_K_REDE.get(rede, 100.0)
        atual_m = _metrica_bruta_rede(it)
        over = (atual_m + k) / (baseline_suave + k)

        copia = dict(it)
        copia["baseline_canal"] = round(baseline_suave, 1)
        copia["n_historico_canal"] = n_hist
        copia["over_score"] = round(over, 2)
        enriquecidos.append(copia)

    estado["atualizado_em"] = iso_agora
    gravar_json(pasta_saida / "baselines_canais.json", estado)
    return enriquecidos, estado


def selecionar_pool_calibrado(
    midias_enriq: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    x_cl: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aplica teto paritário 20x20 com piso >= 0,75x e máximo estrito de 1 item por conta."""
    deb = [x for x in midias_enriq if x.get("tipo") == "debate" and x.get("pautas")]
    pool: list[dict[str, Any]] = []
    titulos_vistos: set[str] = set()

    def empurrar(campo: str, rede: str, canal: str, conta: str, titulo: str, url: str, metrica: str, over: float, base_c: float, pautas: list[str], atores: list[str]) -> bool:
        limpo = limpar_espacos(titulo, 150)
        if len(limpo) < 5:
            return False
        k_tit = limpo.lower()[:72]
        if k_tit in titulos_vistos:
            return False
        titulos_vistos.add(k_tit)
        pool.append({
            "campo": campo,
            "rede": rede,
            "canal": canal,
            "conta": conta,
            "titulo": limpo,
            "url": url,
            "metrica": metrica,
            "over_score": round(over, 2),
            "baseline_canal": round(base_c, 1),
            "pautas": pautas,
            "atores": atores,
        })
        return True

    tetos_campo = {
        "esquerda": (20, 8, 4, 8),
        "direita": (20, 8, 4, 8),
        "centro": (8, 4, 2, 2),
        "instituicao": (12, 5, 3, 4),
        "veiculos": (16, 6, 4, 6),
    }

    for campo, (teto_tot, c_yt, c_cur, c_txt) in tetos_campo.items():
        elegiveis = [
            x for x in deb
            if x.get("campo") == campo and float(x.get("over_score") or 0) >= PISO_OVER_POOL
        ]
        contas_usadas: set[str] = set()
        ids_usados: set[str] = set()
        adicionados_campo = 0

        def colher(sublista: list[dict[str, Any]], limite_sub: int) -> None:
            nonlocal adicionados_campo
            colhidos = 0
            for it in sorted(sublista, key=lambda x: -float(x["over_score"])):
                if colhidos >= limite_sub or adicionados_campo >= teto_tot:
                    break
                iid = str(it.get("id") or "")
                ck = f"{it['rede']}:{it.get('conta') or it.get('canal')}"
                if iid in ids_usados or ck in contas_usadas:
                    continue
                if empurrar(
                    campo,
                    it["rede"],
                    it.get("canal") or "",
                    it.get("conta") or "",
                    it.get("titulo") or "",
                    it.get("url") or "",
                    _fmt_metrica_humana(it),
                    float(it["over_score"]),
                    float(it.get("baseline_canal") or 0),
                    it.get("pautas") or [],
                    it.get("atores") or [],
                ):
                    contas_usadas.add(ck)
                    ids_usados.add(iid)
                    colhidos += 1
                    adicionados_campo += 1

        colher([x for x in elegiveis if x["rede"] == "YouTube"], c_yt)
        colher([x for x in elegiveis if x["rede"] in ("Kwai", "TikTok")], c_cur)
        colher([x for x in elegiveis if x["rede"] in ("Bluesky", "Telegram")], c_txt)
        if adicionados_campo < teto_tot:
            colher(elegiveis, teto_tot - adicionados_campo)

    # Imprensa RSS: até 12 manchetes (máx. 2 por veículo)
    cont_veic: Counter[str] = Counter()
    n_imp = 0
    for m in manchetes_cl:
        if n_imp >= 12:
            break
        if m.get("tipo") == "debate" and m.get("pautas"):
            v = str(m.get("veiculo") or "Imprensa")
            if cont_veic[v] < 2:
                if empurrar("veiculos", "Imprensa", v, v, m.get("titulo") or "", m.get("url") or "", v, 1.0, 0.0, m.get("pautas") or [], m.get("atores") or []):
                    cont_veic[v] += 1
                    n_imp += 1

    # Sinais abertos (Google Trends + X): rotulados como `sinal_aberto` para não inflar `veiculos`
    for g in google_cl[:6]:
        if g.get("tipo") == "debate":
            tit = f"{g['termo']} — {g['manchete']}" if g.get("manchete") else g["termo"]
            empurrar("sinal_aberto", "Google Trends", g.get("veiculo") or "Trends BR", "trends", tit, g.get("url") or "", g.get("volume") or "", 1.5, 0.0, g.get("pautas") or [], g.get("atores") or [])
    for x in x_cl[:6]:
        if x.get("tipo") == "debate":
            empurrar("sinal_aberto", "X", "Trending BR", "x_br", x.get("termo") or "", x.get("url") or "", x.get("volume") or "", 1.5, 0.0, x.get("pautas") or [], x.get("atores") or [])

    auditoria = {
        "total_pool": len(pool),
        "por_campo": dict(Counter(p["campo"] for p in pool)),
        "por_rede": dict(Counter(p["rede"] for p in pool)),
        "piso_overperforming": PISO_OVER_POOL,
        "max_por_conta": 1,
    }
    return pool, auditoria


def _enquadramentos_validados(enq_bruto: Any, itens: list[dict[str, Any]], por_campo: Counter[str]) -> dict[str, str]:
    bruto = enq_bruto if isinstance(enq_bruto, dict) else {}

    def fallback_titulo(alvos: tuple[str, ...]) -> str:
        for it in itens:
            if it["campo"] in alvos:
                return limpar_espacos(it["titulo"], 135)
        return ""

    saida: dict[str, str] = {}
    for chave, alvos in (
        ("esquerda", ("esquerda",)),
        ("direita", ("direita",)),
        ("centro", ("centro",)),
        ("imprensa_institucional", ("veiculos", "instituicao")),
    ):
        if sum(por_campo[c] for c in alvos) <= 0:
            continue
        txt = limpar_espacos(str(bruto.get(chave) or ""), 140)
        saida[chave] = txt or fallback_titulo(alvos)
    return saida


def _assuntos_calibrados_fallback(pool: list[dict[str, Any]], pautas_nomes: dict[str, str]) -> list[dict[str, Any]]:
    por_pauta: dict[str, list[int]] = defaultdict(list)
    for idx, it in enumerate(pool):
        pid = (it.get("pautas") or ["politica_institucional"])[0]
        if pid in pautas_nomes:
            por_pauta[pid].append(idx)
    saida: list[dict[str, Any]] = []
    for pid, ids in sorted(por_pauta.items(), key=lambda kv: -len(kv[1])):
        if len(ids) < 2:
            continue
        itens = sorted((pool[i] for i in ids), key=lambda x: -float(x["over_score"]))
        por_c = Counter(it["campo"] for it in itens if it["campo"] in CAMPOS_ORDEM)
        saida.append({
            "assunto": f"Em debate: {pautas_nomes[pid]}",
            "resumo": itens[0]["titulo"][:145],
            "pauta": pid,
            "pauta_nome": pautas_nomes[pid],
            "total_itens": len(itens),
            "campos": {c: por_c[c] for c in CAMPOS_ORDEM if por_c[c]},
            "enquadramentos": _enquadramentos_validados({}, itens, por_c),
            "redes": list(dict.fromkeys(it["rede"] for it in itens)),
            "itens": [
                {k: it[k] for k in ("campo", "rede", "canal", "titulo", "url", "metrica", "over_score")}
                for it in itens[:10]
            ],
        })
    return saida[:8]


def _gerar_assuntos_calibrados(pool: list[dict[str, Any]], pautas_nomes: dict[str, str]) -> list[dict[str, Any]]:
    if len(pool) < 4:
        return []
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return _assuntos_calibrados_fallback(pool, pautas_nomes)

    modelo = (os.environ.get("GEMINI_MODEL") or MODELO_GEMINI_PADRAO).strip()
    entrada = [
        {
            "id": i,
            "campo": c["campo"],
            "rede": c["rede"],
            "over": f"{c['over_score']}x",
            "texto": c["titulo"],
        }
        for i, c in enumerate(pool)
    ]
    qs = urllib.parse.urlencode({"key": api_key})
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?{qs}"
    payload = json.dumps({
        "systemInstruction": {"parts": [{"text": INSTRUCAO_ASSUNTOS_V2}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(entrada, ensure_ascii=False)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }, ensure_ascii=False).encode("utf-8")

    arr = None
    for tent in range(3):
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=50) as resp:
                bruto = json.loads(resp.read().decode("utf-8"))
            cand = json.loads(bruto["candidates"][0]["content"]["parts"][0]["text"])
            if isinstance(cand, list):
                arr = cand
                break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and tent < 2:
                time.sleep(8 * (tent + 1))
                continue
            print(f"[analytics] aviso Gemini assuntos HTTP {exc.code}")
            break
        except Exception as exc:  # noqa: BLE001
            if tent == 0:
                time.sleep(3)
                continue
            print(f"[analytics] aviso Gemini assuntos ({exc})")
            break

    if not arr:
        return _assuntos_calibrados_fallback(pool, pautas_nomes)

    assuntos: list[dict[str, Any]] = []
    for row in arr:
        if not isinstance(row, dict):
            continue
        nome = limpar_espacos(str(row.get("assunto") or ""), 95)
        resumo = limpar_espacos(str(row.get("resumo") or ""), 150)
        pid = str(row.get("pauta") or "").strip().lower()
        if pid not in pautas_nomes:
            pid = "politica_institucional"
        ids_ok: list[int] = []
        for x in row.get("ids") or []:
            try:
                ix = int(x)
                if 0 <= ix < len(pool) and ix not in ids_ok:
                    ids_ok.append(ix)
            except (ValueError, TypeError):
                continue
        if not nome or len(ids_ok) < 2:
            continue
        itens = sorted((pool[i] for i in ids_ok), key=lambda it: -float(it["over_score"]))
        por_c = Counter(it["campo"] for it in itens if it["campo"] in CAMPOS_ORDEM)
        assuntos.append({
            "assunto": nome,
            "resumo": resumo,
            "pauta": pid,
            "pauta_nome": pautas_nomes[pid],
            "total_itens": len(itens),
            "campos": {c: por_c[c] for c in CAMPOS_ORDEM if por_c[c]},
            "enquadramentos": _enquadramentos_validados(row.get("enquadramentos"), itens, por_c),
            "redes": list(dict.fromkeys(it["rede"] for it in itens)),
            "itens": [
                {k: it[k] for k in ("campo", "rede", "canal", "titulo", "url", "metrica", "over_score")}
                for it in itens[:10]
            ],
        })

    if not assuntos:
        return _assuntos_calibrados_fallback(pool, pautas_nomes)

    assuntos.sort(key=lambda a: (-(("esquerda" in a["campos"]) and ("direita" in a["campos"])), -len(a["campos"]), -a["total_itens"]))
    return assuntos[:9]


def calcular_atores_bayesianos(todos_debate: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    mencoes: dict[str, Counter[str]] = defaultdict(Counter)
    tot_campo: Counter[str] = Counter()
    for it in todos_debate:
        c = it.get("campo") if it.get("campo") in CAMPOS_ORDEM else "veiculos"
        tot_campo[c] += 1
        for a in set(it.get("atores") or []):
            mencoes[a][c] += 1

    n_global = max(1, sum(tot_campo.values()))
    mapa_bruto_completo = {ator: int(sum(cnt.values())) for ator, cnt in mencoes.items()}
    ranking: list[dict[str, Any]] = []

    for ator, cnt in mencoes.items():
        bruto = int(sum(cnt.values()))
        if bruto < 2:
            continue
        p_glob = bruto / n_global
        reg: dict[str, Any] = {"nome": ator, "mencoes_brutas": bruto}
        soma_suave = 0.0
        for c in CAMPOS_ORDEM:
            nc = tot_campo[c]
            kc = cnt[c]
            p_suave = (kc + ALPHA_BAYES_ATORES * p_glob) / (nc + ALPHA_BAYES_ATORES)
            reg[c] = round(100.0 * p_suave, 1)
            soma_suave += reg[c]
        reg["indice_bayes"] = round(soma_suave, 1)
        # Inclinação Direita vs Esquerda em log2 razão suavizada
        p_esq = max(0.2, reg["esquerda"])
        p_dir = max(0.2, reg["direita"])
        reg["inclinacao_dir_esq"] = round(math.log2(p_dir / p_esq), 2)
        ranking.append(reg)

    ranking.sort(key=lambda x: (-x["indice_bayes"], -x["mencoes_brutas"]))
    return ranking[:15], mapa_bruto_completo


def _foco_e_entropia_campos(matriz_yt_linhas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    saida: list[dict[str, Any]] = []
    n_pautas = max(2, len(matriz_yt_linhas))
    for c in CAMPOS_ORDEM:
        pesos = [max(0.0, float(r.get(c) or 0.0)) for r in matriz_yt_linhas]
        soma = sum(pesos)
        if soma <= 0:
            saida.append({"campo": c, "foco_pct": 0.0, "entropia": 1.0, "pauta_lider": "—", "lider_pct": 0.0})
            continue
        probs = [p / soma for p in pesos if p > 0]
        h_norm = (-sum(p * math.log2(p) for p in probs)) / math.log2(n_pautas)
        foco = round(max(0.0, (1.0 - h_norm) * 100.0), 1)
        lider_row = max(matriz_yt_linhas, key=lambda r: float(r.get(c) or 0.0))
        saida.append({
            "campo": c,
            "foco_pct": foco,
            "entropia": round(h_norm, 3),
            "pauta_lider": lider_row["nome"],
            "lider_pct": round(float(lider_row.get(c) or 0.0), 1),
        })
    return saida


def _detectar_blindspots(quadro_matriz: dict[str, Any]) -> list[dict[str, Any]]:
    pontos: list[dict[str, Any]] = []
    rotulos_aba = {"youtube": "YouTube", "curtos": "Kwai + TikTok", "redes": "Bluesky + Telegram"}
    for aba, rotulo in rotulos_aba.items():
        bloco = quadro_matriz.get(aba) or {}
        exemplos_map = bloco.get("exemplos") or {}
        for row in bloco.get("linhas") or []:
            esq = float(row.get("esquerda") or 0.0)
            dir_ = float(row.get("direita") or 0.0)
            dif = round(dir_ - esq, 1)
            if dir_ >= 14.0 and esq <= 5.0 and dif >= 10.0:
                exs = [e for e in (exemplos_map.get(row["id"]) or []) if e.get("campo") == "direita"][:2]
                pontos.append({
                    "plataforma": rotulo,
                    "pauta_id": row["id"],
                    "pauta_nome": row["nome"],
                    "dominante": "direita",
                    "ponto_cego_de": "esquerda",
                    "esquerda_pct": esq,
                    "direita_pct": dir_,
                    "diferenca_pp": abs(dif),
                    "exemplos": exs,
                })
            elif esq >= 14.0 and dir_ <= 5.0 and abs(dif) >= 10.0:
                exs = [e for e in (exemplos_map.get(row["id"]) or []) if e.get("campo") == "esquerda"][:2]
                pontos.append({
                    "plataforma": rotulo,
                    "pauta_id": row["id"],
                    "pauta_nome": row["nome"],
                    "dominante": "esquerda",
                    "ponto_cego_de": "direita",
                    "esquerda_pct": esq,
                    "direita_pct": dir_,
                    "diferenca_pp": abs(dif),
                    "exemplos": exs,
                })
    pontos.sort(key=lambda x: -x["diferenca_pp"])
    return pontos[:8]


def _atualizar_serie_e_detectar_bursts(
    iso_agora: str,
    quadro_matriz: dict[str, Any],
    atores_mencoes: dict[str, int],
    pautas_nomes: dict[str, str],
    pasta_saida: Path,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], int]:
    arq_serie = pasta_saida / "serie_historica.jsonl"
    arq_semente = PASTA_SEMENTE / "serie_inicial.jsonl"

    historico: list[dict[str, Any]] = []
    fonte_leitura = arq_serie if arq_serie.exists() else (arq_semente if arq_semente.exists() else None)
    if fonte_leitura:
        for linha in fonte_leitura.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if not linha:
                continue
            try:
                historico.append(json.loads(linha))
            except ValueError:
                continue

    snap_pautas: dict[str, dict[str, dict[str, float]]] = {}
    for aba in ("youtube", "curtos", "redes"):
        snap_pautas[aba] = {
            r["id"]: {c: float(r.get(c) or 0.0) for c in CAMPOS_ORDEM}
            for r in ((quadro_matriz.get(aba) or {}).get("linhas") or [])
        }

    # Detecta bursts comparando a rodada atual contra as últimas 14 rodadas (~42h) ANTES de empilhar a atual
    bursts: list[dict[str, Any]] = []
    janela_hist = historico[-14:]
    if len(janela_hist) >= 6:
        for aba, rotulo_aba in (("youtube", "YouTube"), ("redes", "Redes")):
            atual_aba = snap_pautas.get(aba) or {}
            for pid, nome_pauta in pautas_nomes.items():
                for campo in ("esquerda", "direita", "veiculos"):
                    serie_ant = [
                        float((((h.get("pautas") or {}).get(aba) or {}).get(pid) or {}).get(campo) or 0.0)
                        for h in janela_hist
                    ]
                    val_atual = float((atual_aba.get(pid) or {}).get(campo) or 0.0)
                    media = statistics.mean(serie_ant)
                    desvio = max(statistics.stdev(serie_ant) if len(serie_ant) >= 2 else 2.5, 2.2)
                    z = round((val_atual - media) / desvio, 2)
                    delta = round(val_atual - media, 1)
                    if z >= 1.8 and val_atual >= 7.0 and delta >= 4.0:
                        bursts.append({
                            "tipo": "explosao" if z >= 2.3 else "subindo",
                            "plataforma": rotulo_aba,
                            "campo": campo,
                            "pauta_id": pid,
                            "pauta_nome": nome_pauta,
                            "media_base_pct": round(media, 1),
                            "atual_pct": round(val_atual, 1),
                            "delta_pp": delta,
                            "z_score": z,
                        })
                    elif z <= -1.6 and media >= 12.0 and delta <= -5.0:
                        bursts.append({
                            "tipo": "esfriando",
                            "plataforma": rotulo_aba,
                            "campo": campo,
                            "pauta_id": pid,
                            "pauta_nome": nome_pauta,
                            "media_base_pct": round(media, 1),
                            "atual_pct": round(val_atual, 1),
                            "delta_pp": delta,
                            "z_score": z,
                        })

    bursts.sort(key=lambda b: -abs(b["z_score"]))

    # Empilha rodada atual (evitando duplicar mesmo timestamp)
    novo_ponto = {
        "gerado_em": iso_agora,
        "pautas": snap_pautas,
        "atores_mencoes": atores_mencoes,
    }
    if historico and historico[-1].get("gerado_em") == iso_agora:
        historico[-1] = novo_ponto
    else:
        historico.append(novo_ponto)
    historico = historico[-MAX_RODADAS_SERIE:]

    arq_serie.parent.mkdir(parents=True, exist_ok=True)
    arq_serie.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in historico) + "\n",
        encoding="utf-8",
    )

    # Monta séries temporais das últimas 40 rodadas (~5 dias) por pauta para gráficos de Lead-Lag na UI
    ultimas = historico[-40:]
    series_ui: dict[str, list[dict[str, Any]]] = {}
    for pid in pautas_nomes:
        pts: list[dict[str, Any]] = []
        for h in ultimas:
            yt_p = (((h.get("pautas") or {}).get("youtube") or {}).get(pid)) or {}
            rd_p = (((h.get("pautas") or {}).get("redes") or {}).get(pid)) or {}
            pts.append({
                "ts": h.get("gerado_em") or "",
                "yt_esq": round(float(yt_p.get("esquerda") or 0.0), 1),
                "yt_dir": round(float(yt_p.get("direita") or 0.0), 1),
                "yt_veic": round(float(yt_p.get("veiculos") or 0.0), 1),
                "rd_esq": round(float(rd_p.get("esquerda") or 0.0), 1),
                "rd_dir": round(float(rd_p.get("direita") or 0.0), 1),
            })
        series_ui[pid] = pts

    return bursts[:12], series_ui, len(historico)


def _top_overperforming(midias_enriq: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retorna os 18 itens de debate que mais superaram a própria linha de base (máx. 1 por conta)."""
    deb = [x for x in midias_enriq if x.get("tipo") == "debate"]
    ordenados = sorted(deb, key=lambda x: -float(x.get("over_score") or 0.0))
    vistos_conta: set[str] = set()
    saida: list[dict[str, Any]] = []
    for it in ordenados:
        ck = f"{it['rede']}:{it.get('conta') or it.get('canal')}"
        if ck in vistos_conta:
            continue
        vistos_conta.add(ck)
        saida.append({
            "rede": it["rede"],
            "campo": it.get("campo") or "veiculos",
            "canal": it.get("canal") or "",
            "conta": it.get("conta") or "",
            "titulo": limpar_espacos(it.get("titulo") or "", 140),
            "url": it.get("url") or "",
            "publicado_em": it.get("publicado_em") or "",
            "metrica": _fmt_metrica_humana(it),
            "baseline_canal": it.get("baseline_canal") or 0.0,
            "n_historico": it.get("n_historico_canal") or 0,
            "over_score": it.get("over_score") or 1.0,
            "pautas_nomes": it.get("pautas_nomes") or [],
        })
        if len(saida) >= 18:
            break
    return saida


def gerar_painel_analytics(
    *,
    ref_dt: Any,
    pautas_nomes: dict[str, str],
    yt_cl: list[dict[str, Any]],
    kwai_cl: list[dict[str, Any]],
    tiktok_cl: list[dict[str, Any]],
    redes_cl: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    x_cl: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
    quadro_matriz: dict[str, Any],
    pasta_saida: Path | None = None,
) -> dict[str, Any]:
    destino = pasta_saida or PASTA_SAIDA
    iso_agora = iso_utc(ref_dt)
    todas_midias = [*yt_cl, *kwai_cl, *tiktok_cl, *redes_cl]

    midias_enriq, estado_base = _atualizar_e_pontuar_itens(todas_midias, iso_agora, destino)
    pool_calibrado, auditoria_pool = selecionar_pool_calibrado(midias_enriq, google_cl, x_cl, manchetes_cl)
    assuntos_v2 = _gerar_assuntos_calibrados(pool_calibrado, pautas_nomes)

    todos_debate = [x for x in [*midias_enriq, *manchetes_cl] if x.get("tipo") == "debate"]
    atores_bayes, mencoes_completas = calcular_atores_bayesianos(todos_debate)

    linhas_yt = (quadro_matriz.get("youtube") or {}).get("linhas") or []
    foco_campos = _foco_e_entropia_campos(linhas_yt)
    blindspots = _detectar_blindspots(quadro_matriz)
    bursts, series_pautas, n_rodadas_hist = _atualizar_serie_e_detectar_bursts(
        iso_agora, quadro_matriz, mencoes_completas, pautas_nomes, destino
    )
    top_over = _top_overperforming(midias_enriq)

    pacote = {
        "meta": {
            "gerado_em": iso_agora,
            "contas_com_baseline": len(estado_base.get("contas") or {}),
            "rodadas_na_serie": n_rodadas_hist,
            "parametros": {
                "teto_paritario_esq_dir": "20x20",
                "piso_overperforming": PISO_OVER_POOL,
                "max_por_conta": 1,
                "alpha_bayes_atores": ALPHA_BAYES_ATORES,
                "prior_m0_canal": PRIOR_M0,
            },
            "auditoria_pool": auditoria_pool,
        },
        "pautas_oficiais": [{"id": k, "nome": v} for k, v in pautas_nomes.items()],
        "foco_campos": foco_campos,
        "bursts": bursts,
        "blindspots": blindspots,
        "assuntos_calibrados": assuntos_v2,
        "overperforming": top_over,
        "atores_bayesianos": atores_bayes,
        "series_pautas": series_pautas,
    }
    gravar_json(destino / "analytics.json", pacote)
    print(
        f"[analytics] pronto: {len(assuntos_v2)} assuntos calibrados (pool={auditoria_pool['total_pool']}), "
        f"{len(bursts)} bursts, {len(blindspots)} blindspots, {n_rodadas_hist} rodadas na série."
    )
    return pacote
