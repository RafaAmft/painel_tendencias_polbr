"""Motor paralelo de Inteligência & Analytics Acadêmico (/analytics/ e polbr/analytics.json).

Implementa as metodologias calibradas do observatório sem alterar o Quadro Geral (/):
1. Overperforming Score causal por conta (média aparada + prior hierárquico m0=3 + piso k por rede).
2. Filtro anti-ruído de programas de grade / lives sem pauta (preservando cortes e lives temáticas).
3. Enriquecimento semântico de sinais abertos (Trends/X) cruzando o corpus em tempo real de Bluesky + Imprensa.
4. Pool da LLM com teto paritário 20x20 (piso >= 0,75x), máx. 1 item por conta e agrupamento em 2 estágios (Ancorar -> Vincular).
5. Pontos Cegos (Blindspots) ancorados em episódios concretos (estilo Ground News) + trava multi-rede (N >= 25).
6. Detecção de Explosões Temporais (Z-score móvel 42h com gatilho verificável), Lead-Lag e Suavização Bayesiana (alpha=25).
"""
from __future__ import annotations

import json
import math
import os
import re
import statistics
import time
import unicodedata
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
    VERSAO_CAMPOS,
    compara_lados,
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

# Padrões de programas diários de grade / íntegras / lives genéricas sem assunto específico
_RE_MARCADOR_GRADE = re.compile(
    r"(?:"
    r"\b(?:fast\s*news|faroeste\s+a\s+brasileira|oeste\s+com\s+elas|oeste\s+sem\s+filtro|arena\s+oeste|"
    r"os\s+pingos\s+nos\s+is|panico|manha\s+brasil|jornal\s+da\s+manha|jornal\s+da\s+record|jornal\s+da\s+band|"
    r"jornal\s+da\s+cultura|jornal\s+nacional|jornal\s+da\s+gazeta|jornal\s+ggn|boletim\s+cnn|cnn\s+360|"
    r"cnn\s+arena|bastidores\s+cnn|forum\s+cafe|forum\s+onze\s+e\s+meia|giro\s+das\s+11|bom\s+dia\s+247|"
    r"noite\s+247|247\s+urgente|live\s+do\s+conde|estudio\s+i|central\s+globonews|conexao\s+globonews|"
    r"oracao\s+da\s+tarde|terco\s+das\s+santas\s+chagas)\b|"
    r"\b(?:assista\s+a\s+integra|integra\s+d[oa]|\d+[aº°]?\s*edicao|melhores\s+momentos|estamos\s+ao\s+vivo|"
    r"ao\s+vivo|live\b)|"
    r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b"
    r")",
    re.IGNORECASE,
)

_RE_LIMPEZA_GRADE = re.compile(
    r"(?:"
    r"https?://\S+|(?:www\.)?(?:youtube\.com|youtu\.be|bsky\.app|t\.me)/\S+|"
    r"\b(?:fast\s*news|faroeste\s+a\s+brasileira|oeste\s+com\s+elas|oeste\s+sem\s+filtro|arena\s+oeste|"
    r"os\s+pingos\s+nos\s+is|panico|manha\s+brasil|jornal\s+da\s+manha|jornal\s+da\s+record|jornal\s+da\s+band|"
    r"jornal\s+da\s+cultura|jornal\s+nacional|jornal\s+da\s+gazeta|jornal\s+ggn|boletim\s+cnn|cnn\s+360|"
    r"cnn\s+arena|bastidores\s+cnn|forum\s+cafe|forum\s+onze\s+e\s+meia|giro\s+das\s+11|bom\s+dia\s+247|"
    r"noite\s+247|247\s+urgente|live\s+do\s+conde|estudio\s+i|central\s+globonews|conexao\s+globonews|"
    r"oracao\s+da\s+tarde|terco\s+das\s+santas\s+chagas|aconteceu\s+na\s+semana)\b|"
    r"\b(?:assista\s+a\s+integra|integra\s+d[oa]|integra|melhores\s+momentos|\d+[aº°]?\s*edicao|edicao|"
    r"estamos\s+ao\s+vivo|ao\s+vivo|live|programa|boletim|jornal|giro|assista|compartilhe|chame|sua|familia|"
    r"segunda|terca|quarta|quinta|sexta|sabado|sabadao|domingo|domingao|hoje|ontem|manha|tarde|noite)\b|"
    r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|\b\d{1,2}h(?:\d{2})?\b"
    r")",
    re.IGNORECASE,
)

_STOPWORDS_CURTAS = {
    "com", "sem", "por", "para", "pelo", "pela", "pelos", "pelas", "dos", "das",
    "nos", "nas", "num", "numa", "que", "como", "mais", "menos", "muito", "sobre",
    "entre", "apos", "ate", "isso", "esse", "essa", "este", "esta", "seu", "sua",
    "seus", "suas", "ele", "ela", "eles", "elas", "nao", "sim", "vai", "vem", "foi",
    "ser", "sao", "esta", "estao", "tem", "ter", "veja", "video", "novo", "nova",
}

INSTRUCAO_ASSUNTOS_V2_ANCORA = """Você é o editor-chefe de um observatório científico e apartidário da agenda pública brasileira.
Receberá ~85 itens pré-selecionados com paridade estrita entre campos e no máximo 1 publicação por canal.
Cada item traz `id`, `campo` (`esquerda`, `direita`, `centro`, `religioso`, `instituicao`, `veiculos` ou `sinal_aberto`), `rede`, `over` (múltiplo sobre a média do canal), `pauta`, `atores` e `texto`.

ESTÁGIO 1 — Descubra e agrupe os **6 a 9 acontecimentos ou embates concretos** mais importantes da rodada:
- **CONECTE TODAS AS REAÇÕES AO MESMO FATO:** criadores de `esquerda` e `direita` frequentemente comentam a mesma notícia usando ironia, apelidos ou foco lateral. Use `atores`, `pauta` e `texto` para reunir TODOS os IDs que tratam ou reagem ao mesmo episódio!
- `assunto`: título claro, jornalístico e específico do episódio ou embate (4 a 10 palavras).
- `resumo`: 1 frase neutra descrevendo o fato em disputa (máx. 145 caracteres).
- `pauta`: chave principal dentre: economia_fiscal, trabalho, seguranca_justica, clima_desastres, politica_institucional, educacao, saude_publica, costumes_redes, externa, desinformacao.
- `termos_chave`: lista de 3 a 6 palavras/nomes específicos deste episódio (ex.: ["dosimetria", "stf", "anistia", "moraes"]).
- `ids`: lista de TODOS os inteiros de entrada que pertencem ou reagem a este episódio (mínimo 2 IDs).
- `enquadramentos`: síntese de 1 frase (máx. 135 caracteres cada) de COMO cada campo presente nos `ids` narra este episódio (use "" para campos ausentes nos `ids`):
  - `esquerda`: argumento central nos itens com `campo="esquerda"` (ou "").
  - `direita`: argumento central nos itens com `campo="direita"` (ou "").
  - `centro`: posicionamento nos itens com `campo="centro"` (ou "").
  - `religioso`: leitura dos líderes e canais religiosos nos itens com `campo="religioso"` (ou "").
  - `imprensa_institucional`: registro factual nos itens com `campo="veiculos"` ou `"instituicao"` (ou "").
- Retorne SOMENTE um JSON array válido."""

INSTRUCAO_ASSUNTOS_V2_VINCULO = """Você é o analista de vinculação de um observatório apartidário da agenda pública brasileira.
Receberá:
1. `assuntos`: a lista numerada (`idx`: 0..N-1) dos acontecimentos concretos já descobertos nesta rodada.
2. `orfaos`: publicações do pool que ainda não foram vinculadas.

TAREFA (ESTÁGIO 2):
- Examine cada publicação em `orfaos`. Se ela claramente noticia, comenta, ironiza, critica ou defende o MESMO episódio específico de algum item em `assuntos`, vincule-a informando `{"id": <id_do_orfao>, "idx": <idx_do_assunto>}`.
- NÃO force vínculos vagos (só vincule quando tratar do mesmo episódio/embate concreto, não apenas do mesmo político em outro tema desconexo).
- Para os assuntos que receberem novas vozes de campos antes ausentes, envie em `enquadramentos_extras` (chave = string do `idx`) uma frase curta (máx. 135 caracteres) sintetizando o argumento daquele campo (`esquerda`, `direita`, `centro`, `religioso` ou `imprensa_institucional`).
- Retorne SOMENTE um JSON objeto válido no formato:
{"vinculos": [{"id": 12, "idx": 0}], "enquadramentos_extras": {"0": {"esquerda": "...", "direita": "..."}}}"""


def _sem_acentos(txt: str) -> str:
    nfkd = unicodedata.normalize("NFKD", txt or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def eh_titulo_programa_generico(titulo: str) -> bool:
    """Identifica íntegras de telejornais, boletins diários e lives sem pauta específica no título.

    Preserva cortes jornalísticos ou lives temáticas que tragam assunto substantivo
    (ex.: 'Gilmar propõe regra... | BOLETIM CNN' ou 'Ao vivo: Lula e Janones falam com o Exército').
    """
    limpo = limpar_espacos(titulo or "", 240)
    if not limpo:
        return True
    norm = _sem_acentos(limpo).lower()

    # Títulos curtíssimos compostos só por chamada de live + link
    sem_urls = re.sub(r"https?://\S+|(?:www\.)?(?:youtube\.com|youtu\.be|bsky\.app|t\.me)/\S+", " ", norm)
    palavras_cruas = [w for w in re.findall(r"[a-z0-9]{3,}", sem_urls) if w not in _STOPWORDS_CURTAS]
    if len(palavras_cruas) <= 1 and ("live" in norm or "vivo" in norm):
        return True

    if not _RE_MARCADOR_GRADE.search(norm):
        return False

    residual = _RE_LIMPEZA_GRADE.sub(" ", norm)
    substantivas = [
        w for w in re.findall(r"[a-z]{3,}", residual)
        if w not in _STOPWORDS_CURTAS
    ]
    return len(substantivas) < 4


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
        campo = str(it.get("campo") or "veiculos")
        conta = str(it.get("conta") or it.get("canal") or "").strip()
        chave = f"{rede}|{conta}"
        val = _metrica_bruta_rede(it)
        med_c, n_hist = base_conta.get(chave, (0.0, 0))
        prior_g = mediana_grupo.get((rede, campo), PISO_K_REDE.get(rede, 50.0))
        piso_k = PISO_K_REDE.get(rede, 50.0)

        baseline_suave = (n_hist * med_c + PRIOR_M0 * prior_g) / (n_hist + PRIOR_M0) if n_hist > 0 else prior_g
        over = (val + piso_k) / (baseline_suave + piso_k)

        copia = dict(it)
        copia["baseline_canal"] = round(baseline_suave, 1)
        copia["n_historico_canal"] = n_hist
        copia["over_score"] = round(over, 2)
        copia["eh_programa_grade"] = eh_titulo_programa_generico(str(it.get("titulo") or ""))
        enriquecidos.append(copia)

    estado["atualizado_em"] = iso_agora
    gravar_json(pasta_saida / "baselines_canais.json", estado)
    return enriquecidos, estado


def _tokens_busca_termo(termo: str) -> list[str]:
    limpo = re.sub(r"[#@]", " ", _sem_acentos(termo or "").lower())
    # Separa CamelCase em hashtags como #Escala6x1 ou #PECdaSeguranca
    camel = re.sub(r"([a-z])([A-Z0-9])", r"\1 \2", termo or "")
    combinado = f"{limpo} {_sem_acentos(camel).lower()}"
    toks = [w for w in re.findall(r"[a-z0-9]{4,}", combinado) if w not in _STOPWORDS_CURTAS]
    return list(dict.fromkeys(toks))


def _contextualizar_termo_com_bluesky_imprensa(
    termo: str,
    midias_enriq: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
) -> tuple[str, list[str], list[str]]:
    """Usa os posts vivos do Bluesky (imprensa/instituições/vozes) + RSS para dar contexto factual a Trends secos."""
    toks = _tokens_busca_termo(termo)
    if not toks:
        return "", [], []

    candidatos: list[tuple[int, float, dict[str, Any]]] = []
    # Prioriza Bluesky de veículos/instituições e manchetes RSS como sensores factuais rápidos
    for m in manchetes_cl:
        if m.get("tipo") != "debate":
            continue
        txt_n = _sem_acentos(str(m.get("titulo") or "")).lower()
        hits = sum(1 for tk in toks if tk in txt_n)
        if hits > 0:
            candidatos.append((hits * 3 + 2, 1.5, m))

    for it in midias_enriq:
        if it.get("rede") != "Bluesky" or it.get("tipo") != "debate" or it.get("eh_programa_grade"):
            continue
        txt_n = _sem_acentos(str(it.get("titulo") or "")).lower()
        hits = sum(1 for tk in toks if tk in txt_n)
        if hits > 0:
            bonus_fonte = 2 if it.get("campo") in ("veiculos", "instituicao") else 1
            candidatos.append((hits * 3 + bonus_fonte, float(it.get("over_score") or 1.0), it))

    if not candidatos:
        return "", [], []

    candidatos.sort(key=lambda x: (-x[0], -x[1]))
    melhor = candidatos[0][2]
    fonte = str(melhor.get("veiculo") or melhor.get("canal") or "Bluesky")
    trecho = limpar_espacos(str(melhor.get("titulo") or ""), 115)
    return f"{fonte}: {trecho}", list(melhor.get("pautas") or []), list(melhor.get("atores") or [])


def selecionar_pool_calibrado(
    midias_enriq: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    x_cl: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aplica teto paritário 20x20 com piso >= 0,75x, máx. 1/conta e exclusão de programas genéricos."""
    filtrados_grade = sum(
        1 for x in midias_enriq
        if x.get("tipo") == "debate" and x.get("eh_programa_grade")
    )
    deb = [
        x for x in midias_enriq
        if x.get("tipo") == "debate" and x.get("pautas") and not x.get("eh_programa_grade")
    ]
    pool: list[dict[str, Any]] = []
    titulos_vistos: set[str] = set()

    def empurrar(
        campo: str,
        rede: str,
        canal: str,
        conta: str,
        titulo: str,
        url: str,
        metrica: str,
        over: float,
        base_c: float,
        pautas: list[str],
        atores: list[str],
    ) -> bool:
        limpo = limpar_espacos(titulo, 185)
        if len(limpo) < 5:
            return False
        k_tit = limpo.lower()[:76]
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
        "religioso": (6, 4, 1, 1),
        "instituicao": (12, 5, 3, 4),
        "veiculos": (16, 5, 3, 8),  # prioriza 8 slots para Bluesky/Telegram dos veículos em tempo real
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
                if empurrar(
                    "veiculos", "Imprensa", v, v, m.get("titulo") or "", m.get("url") or "",
                    v, 1.0, 0.0, m.get("pautas") or [], m.get("atores") or [],
                ):
                    cont_veic[v] += 1
                    n_imp += 1

    # Sinais abertos (Google Trends + X) enriquecidos pelo sensor Bluesky + Imprensa
    sinais_contextualizados = 0
    for g in google_cl[:6]:
        if g.get("tipo") == "debate":
            manchete_g = str(g.get("manchete") or "").strip()
            pautas_g = list(g.get("pautas") or [])
            atores_g = list(g.get("atores") or [])
            if not manchete_g:
                ctx_bsky, p_b, a_b = _contextualizar_termo_com_bluesky_imprensa(g.get("termo") or "", midias_enriq, manchetes_cl)
                if ctx_bsky:
                    manchete_g = ctx_bsky
                    sinais_contextualizados += 1
                    if not pautas_g:
                        pautas_g = p_b
                    if not atores_g:
                        atores_g = a_b
            tit = f"{g['termo']} — {manchete_g}" if manchete_g else str(g.get("termo") or "")
            empurrar("sinal_aberto", "Google Trends", g.get("veiculo") or "Trends BR", "trends", tit, g.get("url") or "", g.get("volume") or "", 1.5, 0.0, pautas_g, atores_g)

    for x in x_cl[:6]:
        if x.get("tipo") == "debate":
            termo_x = str(x.get("termo") or "")
            pautas_x = list(x.get("pautas") or [])
            atores_x = list(x.get("atores") or [])
            ctx_bsky, p_b, a_b = _contextualizar_termo_com_bluesky_imprensa(termo_x, midias_enriq, manchetes_cl)
            if ctx_bsky:
                tit_x = f"{termo_x} ({ctx_bsky})"
                sinais_contextualizados += 1
                if not pautas_x:
                    pautas_x = p_b
                if not atores_x:
                    atores_x = a_b
            else:
                tit_x = termo_x
            empurrar("sinal_aberto", "X", "Trending BR", "x_br", tit_x, x.get("url") or "", x.get("volume") or "", 1.5, 0.0, pautas_x, atores_x)

    auditoria = {
        "total_pool": len(pool),
        "por_campo": dict(Counter(p["campo"] for p in pool)),
        "por_rede": dict(Counter(p["rede"] for p in pool)),
        "piso_overperforming": PISO_OVER_POOL,
        "max_por_conta": 1,
        "filtrados_programa_grade": filtrados_grade,
        "sinais_contextualizados_bluesky": sinais_contextualizados,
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
        ("religioso", ("religioso",)),
        ("imprensa_institucional", ("veiculos", "instituicao")),
    ):
        if sum(por_campo[c] for c in alvos) <= 0:
            continue
        txt = limpar_espacos(str(bruto.get(chave) or ""), 140)
        saida[chave] = txt or fallback_titulo(alvos)
    return saida


def _selecionar_itens_proveniencia(itens: list[dict[str, Any]], limite: int = 18) -> list[dict[str, Any]]:
    """Garante diversidade de campos na lista de fontes exibidas antes de preencher por maior over_score."""
    ordenados = sorted(itens, key=lambda it: -float(it["over_score"]))
    escolhidos: list[dict[str, Any]] = []
    usados: set[int] = set()
    # Primeiro garante até 2 representantes de cada campo presente no assunto
    for c_alvo in ("esquerda", "direita", "centro", "religioso", "veiculos", "instituicao", "sinal_aberto"):
        n_c = 0
        for idx, it in enumerate(ordenados):
            if it["campo"] == c_alvo and idx not in usados:
                escolhidos.append(it)
                usados.add(idx)
                n_c += 1
                if n_c >= 2 or len(escolhidos) >= limite:
                    break
    for idx, it in enumerate(ordenados):
        if len(escolhidos) >= limite:
            break
        if idx not in usados:
            escolhidos.append(it)
            usados.add(idx)
    escolhidos.sort(key=lambda it: -float(it["over_score"]))
    return [
        {k: it[k] for k in ("campo", "rede", "canal", "titulo", "url", "metrica", "over_score")}
        for it in escolhidos
    ]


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
            "itens": _selecionar_itens_proveniencia(itens, 18),
        })
    return saida[:8]


def _chamar_gemini_json(url: str, instrucao: str, dados_usuario: Any, timeout_s: int = 52) -> Any:
    payload = json.dumps({
        "systemInstruction": {"parts": [{"text": instrucao}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(dados_usuario, ensure_ascii=False)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }, ensure_ascii=False).encode("utf-8")

    for tent in range(3):
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                bruto = json.loads(resp.read().decode("utf-8"))
            return json.loads(bruto["candidates"][0]["content"]["parts"][0]["text"])
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and tent < 2:
                time.sleep(7 * (tent + 1))
                continue
            print(f"[analytics] aviso Gemini HTTP {exc.code}")
            return None
        except Exception as exc:  # noqa: BLE001
            if tent == 0:
                time.sleep(3)
                continue
            print(f"[analytics] aviso Gemini ({exc})")
            return None
    return None


def _vincular_orfaos_deterministico(
    pool: list[dict[str, Any]],
    rascunhos: list[dict[str, Any]],
    ids_ja_alocados: set[int],
) -> int:
    """Resgate léxico/entidades conservador para órfãos claros (mesmos termos nucleares + ator/pauta)."""
    adicionados = 0
    for idx_item, it in enumerate(pool):
        if idx_item in ids_ja_alocados:
            continue
        txt_it = _sem_acentos(it["titulo"]).lower()
        atores_it = set(it.get("atores") or [])
        pautas_it = set(it.get("pautas") or [])

        melhor_g = -1
        melhor_pts = 0
        for g_idx, g in enumerate(rascunhos):
            termos_g = g["termos_norm"]
            hits_termo = sum(1 for tk in termos_g if len(tk) >= 4 and tk in txt_it)
            atores_comuns = len(atores_it & g["atores_grupo"])
            mesma_pauta = 1 if g["pauta"] in pautas_it else 0
            pts = hits_termo * 2 + atores_comuns * 2 + mesma_pauta
            # Exige pelo menos 1 termo específico do episódio E confirmação de ator/pauta/2º termo
            if hits_termo >= 1 and pts >= 5 and pts > melhor_pts:
                melhor_pts = pts
                melhor_g = g_idx
        if melhor_g >= 0:
            rascunhos[melhor_g]["ids"].append(idx_item)
            ids_ja_alocados.add(idx_item)
            adicionados += 1
    return adicionados


def _gerar_assuntos_calibrados(pool: list[dict[str, Any]], pautas_nomes: dict[str, str]) -> list[dict[str, Any]]:
    """Agrupamento em 2 estágios (Ancorar -> Vincular) com metadados de atores e pauta."""
    if len(pool) < 4:
        return []
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return _assuntos_calibrados_fallback(pool, pautas_nomes)

    modelo = (os.environ.get("GEMINI_MODEL") or MODELO_GEMINI_PADRAO).strip()
    qs = urllib.parse.urlencode({"key": api_key})
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?{qs}"

    entrada = [
        {
            "id": i,
            "campo": c["campo"],
            "rede": c["rede"],
            "over": f"{c['over_score']}x",
            "pauta": (c.get("pautas") or [""])[0],
            "atores": (c.get("atores") or [])[:4],
            "texto": c["titulo"],
        }
        for i, c in enumerate(pool)
    ]

    arr = _chamar_gemini_json(url, INSTRUCAO_ASSUNTOS_V2_ANCORA, entrada, timeout_s=55)
    if not isinstance(arr, list) or not arr:
        return _assuntos_calibrados_fallback(pool, pautas_nomes)

    rascunhos: list[dict[str, Any]] = []
    ids_alocados: set[int] = set()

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
                if 0 <= ix < len(pool) and ix not in ids_alocados and ix not in ids_ok:
                    ids_ok.append(ix)
            except (ValueError, TypeError):
                continue
        if not nome or len(ids_ok) < 2:
            continue
        for ix in ids_ok:
            ids_alocados.add(ix)

        termos_brutos = row.get("termos_chave") if isinstance(row.get("termos_chave"), list) else []
        palavras_nome = [w for w in re.findall(r"[a-z0-9]{4,}", _sem_acentos(nome).lower()) if w not in _STOPWORDS_CURTAS]
        termos_norm = list(dict.fromkeys([
            *[_sem_acentos(str(t)).lower().strip() for t in termos_brutos if len(str(t).strip()) >= 4],
            *palavras_nome,
        ]))
        atores_grupo = {a for ix in ids_ok for a in (pool[ix].get("atores") or [])}
        rascunhos.append({
            "assunto": nome,
            "resumo": resumo,
            "pauta": pid,
            "ids": ids_ok,
            "enquadramentos_brutos": dict(row.get("enquadramentos") or {}) if isinstance(row.get("enquadramentos"), dict) else {},
            "termos_norm": termos_norm,
            "atores_grupo": atores_grupo,
        })

    if not rascunhos:
        return _assuntos_calibrados_fallback(pool, pautas_nomes)

    # ESTÁGIO 2 — Vinculação focada dos itens órfãos aos acontecimentos descobertos
    orfaos = [entrada[i] for i in range(len(pool)) if i not in ids_alocados]
    if len(orfaos) >= 2:
        pacote_vinc = {
            "assuntos": [
                {
                    "idx": idx_g,
                    "assunto": g["assunto"],
                    "resumo": g["resumo"],
                    "pauta": g["pauta"],
                    "termos_chave": g["termos_norm"][:6],
                }
                for idx_g, g in enumerate(rascunhos)
            ],
            "orfaos": orfaos,
        }
        resp_vinc = _chamar_gemini_json(url, INSTRUCAO_ASSUNTOS_V2_VINCULO, pacote_vinc, timeout_s=45)
        if isinstance(resp_vinc, dict):
            for v in resp_vinc.get("vinculos") or []:
                if not isinstance(v, dict):
                    continue
                try:
                    id_item = int(v.get("id"))
                    idx_g = int(v.get("idx"))
                except (ValueError, TypeError):
                    continue
                if 0 <= id_item < len(pool) and id_item not in ids_alocados and 0 <= idx_g < len(rascunhos):
                    rascunhos[idx_g]["ids"].append(id_item)
                    ids_alocados.add(id_item)
            extras_enq = resp_vinc.get("enquadramentos_extras")
            if isinstance(extras_enq, dict):
                for k_idx, mapa_c in extras_enq.items():
                    try:
                        idx_g = int(k_idx)
                    except (ValueError, TypeError):
                        continue
                    if 0 <= idx_g < len(rascunhos) and isinstance(mapa_c, dict):
                        for ch_c, txt_c in mapa_c.items():
                            if txt_c and not rascunhos[idx_g]["enquadramentos_brutos"].get(ch_c):
                                rascunhos[idx_g]["enquadramentos_brutos"][ch_c] = txt_c

    # Resgate determinístico complementar caso ainda restem órfãos óbvios
    _vincular_orfaos_deterministico(pool, rascunhos, ids_alocados)

    assuntos: list[dict[str, Any]] = []
    for g in rascunhos:
        itens = sorted((pool[i] for i in g["ids"]), key=lambda it: -float(it["over_score"]))
        por_c = Counter(it["campo"] for it in itens if it["campo"] in CAMPOS_ORDEM)
        pid = g["pauta"]
        assuntos.append({
            "assunto": g["assunto"],
            "resumo": g["resumo"],
            "pauta": pid,
            "pauta_nome": pautas_nomes[pid],
            "total_itens": len(itens),
            "campos": {c: por_c[c] for c in CAMPOS_ORDEM if por_c[c]},
            "enquadramentos": _enquadramentos_validados(g["enquadramentos_brutos"], itens, por_c),
            "redes": list(dict.fromkeys(it["rede"] for it in itens)),
            "itens": _selecionar_itens_proveniencia(itens, 18),
        })

    assuntos.sort(key=lambda a: (-(("esquerda" in a["campos"]) and ("direita" in a["campos"])), -len(a["campos"]), -a["total_itens"]))
    return assuntos[:9]


def _descrever_inclinacao_humana(inc_log2: float) -> tuple[str, float, int]:
    """Converte log2(Dir/Esq) em rótulo humano claro, razão em vezes e posição 0..100 na barra divergente."""
    razao = round(2.0 ** abs(inc_log2), 1)
    # Mapeia [-3.0, +3.0] suavemente para [8, 92], com 50 no centro exato
    pos = int(round(50.0 + max(-42.0, min(42.0, (inc_log2 / 3.0) * 42.0))))
    if abs(inc_log2) < 0.45:
        return "Transversal (equilíbrio Esq × Dir)", 1.0, pos
    if inc_log2 >= 0.45:
        return f"Pautado {razao:.1f}× mais pela Direita".replace(".", ","), razao, pos
    return f"Pautado {razao:.1f}× mais pela Esquerda".replace(".", ","), razao, pos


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
        p_esq = max(0.2, reg["esquerda"])
        p_dir = max(0.2, reg["direita"])
        inc = round(math.log2(p_dir / p_esq), 2)
        rotulo_inc, razao_x, pos_barra = _descrever_inclinacao_humana(inc)
        reg["inclinacao_dir_esq"] = inc
        reg["razao_vezes"] = razao_x
        reg["rotulo_inclinacao"] = rotulo_inc
        reg["posicao_barra"] = pos_barra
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


def _detectar_blindspots(
    assuntos_calibrados: list[dict[str, Any]],
    todos_debate: list[dict[str, Any]],
    pautas_nomes: dict[str, str],
) -> list[dict[str, Any]]:
    """Detecta Pontos Cegos reais estilo Ground News:
    1) Episódios concretos com >= 3 fontes (Imprensa + um campo) ignorados pelo campo oposto;
    2) Macro-pautas consolidadas em todas as redes combinadas (somente quando ambos os campos têm N >= 20 itens).
    """
    pontos: list[dict[str, Any]] = []
    pautas_ja_cobertas: set[tuple[str, str]] = set()

    # 1. Episódios concretos vindos dos Assuntos Calibrados (multi-rede)
    for a in assuntos_calibrados:
        campos = a.get("campos") or {}
        n_esq = int(campos.get("esquerda") or 0)
        n_dir = int(campos.get("direita") or 0)
        n_imp = int(campos.get("veiculos") or 0) + int(campos.get("instituicao") or 0)
        tot = int(a.get("total_itens") or 0)
        if tot < 3:
            continue

        # Ponto cego na Esquerda: Direita + Imprensa cobrem (>= 3 vozes) e Esquerda = 0 (ou >= 4:1)
        if (n_esq == 0 and n_dir >= 1 and (n_dir + n_imp) >= 3) or (n_dir >= 4 and n_esq <= 1):
            exs = [it for it in (a.get("itens") or []) if it.get("campo") in ("direita", "veiculos")][:2]
            pontos.append({
                "tipo_blindspot": "episodio",
                "plataforma": " · ".join((a.get("redes") or [])[:3]),
                "pauta_id": a["pauta"],
                "pauta_nome": a["assunto"],
                "categoria_nome": a["pauta_nome"],
                "dominante": "direita",
                "ponto_cego_de": "esquerda",
                "esquerda_vozes": n_esq,
                "direita_vozes": n_dir,
                "imprensa_vozes": n_imp,
                "esquerda_pct": round(100.0 * n_esq / max(1, tot), 1),
                "direita_pct": round(100.0 * n_dir / max(1, tot), 1),
                "diferenca_pp": round(100.0 * (n_dir + n_imp - n_esq) / max(1, tot), 1),
                "exemplos": exs,
            })
            pautas_ja_cobertas.add((a["pauta"], "esquerda"))

        # Ponto cego na Direita: Esquerda + Imprensa cobrem (>= 3 vozes) e Direita = 0 (ou >= 4:1)
        elif (n_dir == 0 and n_esq >= 1 and (n_esq + n_imp) >= 3) or (n_esq >= 4 and n_dir <= 1):
            exs = [it for it in (a.get("itens") or []) if it.get("campo") in ("esquerda", "veiculos", "instituicao")][:2]
            pontos.append({
                "tipo_blindspot": "episodio",
                "plataforma": " · ".join((a.get("redes") or [])[:3]),
                "pauta_id": a["pauta"],
                "pauta_nome": a["assunto"],
                "categoria_nome": a["pauta_nome"],
                "dominante": "esquerda",
                "ponto_cego_de": "direita",
                "esquerda_vozes": n_esq,
                "direita_vozes": n_dir,
                "imprensa_vozes": n_imp,
                "esquerda_pct": round(100.0 * n_esq / max(1, tot), 1),
                "direita_pct": round(100.0 * n_dir / max(1, tot), 1),
                "diferenca_pp": round(100.0 * (n_esq + n_imp - n_dir) / max(1, tot), 1),
                "exemplos": exs,
            })
            pautas_ja_cobertas.add((a["pauta"], "direita"))

    # 2. Macro-pautas unificando TODAS as redes (elimina distorção de aba pequena como Kwai isolado)
    itens_esq = [it for it in todos_debate if it.get("campo") == "esquerda" and not it.get("eh_programa_grade")]
    itens_dir = [it for it in todos_debate if it.get("campo") == "direita" and not it.get("eh_programa_grade")]
    itens_imp = [it for it in todos_debate if it.get("campo") in ("veiculos", "instituicao") and not it.get("eh_programa_grade")]

    if len(itens_esq) >= 15 and len(itens_dir) >= 15:
        cnt_esq: Counter[str] = Counter()
        cnt_dir: Counter[str] = Counter()
        cnt_imp: Counter[str] = Counter()
        for it in itens_esq:
            for p in set(it.get("pautas") or []):
                cnt_esq[p] += 1
        for it in itens_dir:
            for p in set(it.get("pautas") or []):
                cnt_dir[p] += 1
        for it in itens_imp:
            for p in set(it.get("pautas") or []):
                cnt_imp[p] += 1

        tot_e = max(1, len(itens_esq))
        tot_d = max(1, len(itens_dir))
        for pid, nome_p in pautas_nomes.items():
            pct_e = round(100.0 * cnt_esq[pid] / tot_e, 1)
            pct_d = round(100.0 * cnt_dir[pid] / tot_d, 1)
            dif = round(pct_d - pct_e, 1)

            if pct_d >= 15.0 and pct_e <= 4.0 and dif >= 12.0 and (pid, "esquerda") not in pautas_ja_cobertas:
                exs_d = sorted(
                    [x for x in itens_dir if pid in (x.get("pautas") or [])],
                    key=lambda x: -float(x.get("over_score") or 1.0),
                )[:2]
                pontos.append({
                    "tipo_blindspot": "macro_pauta",
                    "plataforma": "Consolidado Multi-Rede",
                    "pauta_id": pid,
                    "pauta_nome": f"Tema: {nome_p}",
                    "categoria_nome": nome_p,
                    "dominante": "direita",
                    "ponto_cego_de": "esquerda",
                    "esquerda_vozes": cnt_esq[pid],
                    "direita_vozes": cnt_dir[pid],
                    "imprensa_vozes": cnt_imp[pid],
                    "esquerda_pct": pct_e,
                    "direita_pct": pct_d,
                    "diferenca_pp": abs(dif),
                    "exemplos": [
                        {"canal": e.get("canal") or e.get("veiculo") or "", "titulo": limpar_espacos(e.get("titulo") or "", 110), "url": e.get("url") or ""}
                        for e in exs_d
                    ],
                })
            elif pct_e >= 15.0 and pct_d <= 4.0 and abs(dif) >= 12.0 and (pid, "direita") not in pautas_ja_cobertas:
                exs_e = sorted(
                    [x for x in itens_esq if pid in (x.get("pautas") or [])],
                    key=lambda x: -float(x.get("over_score") or 1.0),
                )[:2]
                pontos.append({
                    "tipo_blindspot": "macro_pauta",
                    "plataforma": "Consolidado Multi-Rede",
                    "pauta_id": pid,
                    "pauta_nome": f"Tema: {nome_p}",
                    "categoria_nome": nome_p,
                    "dominante": "esquerda",
                    "ponto_cego_de": "direita",
                    "esquerda_vozes": cnt_esq[pid],
                    "direita_vozes": cnt_dir[pid],
                    "imprensa_vozes": cnt_imp[pid],
                    "esquerda_pct": pct_e,
                    "direita_pct": pct_d,
                    "diferenca_pp": abs(dif),
                    "exemplos": [
                        {"canal": e.get("canal") or e.get("veiculo") or "", "titulo": limpar_espacos(e.get("titulo") or "", 110), "url": e.get("url") or ""}
                        for e in exs_e
                    ],
                })

    pontos.sort(key=lambda x: (0 if x.get("tipo_blindspot") == "episodio" else 1, -float(x["diferenca_pp"])))
    return pontos[:6]


def _buscar_gatilho_burst(
    midias_enriq: list[dict[str, Any]],
    aba: str,
    campo: str,
    pauta_id: str,
) -> dict[str, Any] | None:
    redes_aba = ("YouTube",) if aba == "youtube" else ("Bluesky", "Telegram")
    cands = [
        it for it in midias_enriq
        if it.get("tipo") == "debate"
        and not it.get("eh_programa_grade")
        and it.get("rede") in redes_aba
        and compara_lados(it)
        and it.get("campo") == campo
        and pauta_id in (it.get("pautas") or [])
    ]
    if not cands:
        return None
    top = max(cands, key=lambda x: float(x.get("over_score") or 0.0))
    return {
        "rede": top.get("rede") or "",
        "canal": top.get("canal") or "",
        "titulo": limpar_espacos(top.get("titulo") or "", 115),
        "url": top.get("url") or "",
        "over_score": top.get("over_score") or 1.0,
    }


def _calcular_resumo_lead_lag(
    series_ui: dict[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Calcula dinâmica recente (12h) e precedência temporal (quem subiu primeiro na janela de 48h) por pauta."""
    resumo: dict[str, dict[str, Any]] = {}

    for pid, pts in series_ui.items():
        Janela = pts[-16:]  # últimas ~48h (16 rodadas de 3h)
        info_pauta: dict[str, Any] = {}
        for pref, nomes_chaves in (
            ("yt", [("yt_veic", "Veículos"), ("yt_esq", "Esquerda"), ("yt_dir", "Direita")]),
            ("rd", [("rd_veic", "Veículos (Bluesky+TG)"), ("rd_esq", "Esquerda (Telegram)"), ("rd_dir", "Direita (Telegram)")]),
        ):
            if len(Janela) < 4:
                info_pauta[pref] = {"resumo": "Acumulando rodadas para medir precedência temporal.", "deltas_12h": {}}
                continue

            deltas_12h: dict[str, float] = {}
            picos_idx: list[tuple[int, str, float]] = []
            atuais: list[tuple[float, str]] = []

            for k_serie, rotulo in nomes_chaves:
                vals = [float(p.get(k_serie) or 0.0) for p in Janela]
                atual = vals[-1]
                ref_12h = vals[-5] if len(vals) >= 5 else vals[0]
                deltas_12h[k_serie] = round(atual - ref_12h, 1)
                atuais.append((atual, rotulo))

                # Detecta a primeira rodada na janela em que o campo deu salto >= +5 pp acima do início da janela
                base_ini = statistics.mean(vals[:3]) if len(vals) >= 3 else vals[0]
                for idx_t, v in enumerate(vals):
                    if v >= 8.0 and (v - base_ini) >= 5.0:
                        picos_idx.append((idx_t, rotulo, round(v, 1)))
                        break

            atuais.sort(reverse=True)
            lider_atual_val, lider_atual_nome = atuais[0]

            if picos_idx:
                picos_idx.sort(key=lambda x: x[0])
                t_prim, nome_prim, _ = picos_idx[0]
                if len(picos_idx) >= 2 and picos_idx[1][0] > t_prim:
                    horas_antes = (picos_idx[1][0] - t_prim) * 3
                    nome_seg = picos_idx[1][1]
                    frase = f"Nas últimas 48h, {nome_prim} acelerou primeiro (~{horas_antes}h antes de {nome_seg}). Agora {lider_atual_nome} lidera com {lider_atual_val}%."
                else:
                    frase = f"Arrancada puxada por {nome_prim} na janela de 48h. No momento, {lider_atual_nome} concentra {lider_atual_val}% da atenção."
            else:
                if lider_atual_val < 3.0:
                    frase = "Pauta em baixa tração nesta janela (< 3% da atenção em todos os campos)."
                else:
                    frase = f"Sem pico abrupto de contágio em 48h; {lider_atual_nome} mantém a maior fatia atual ({lider_atual_val}%)."

            info_pauta[pref] = {
                "resumo": frase,
                "deltas_12h": deltas_12h,
            }
        resumo[pid] = info_pauta
    return resumo


def _atualizar_serie_e_detectar_bursts(
    iso_agora: str,
    quadro_matriz: dict[str, Any],
    atores_mencoes: dict[str, int],
    pautas_nomes: dict[str, str],
    midias_enriq: list[dict[str, Any]],
    pasta_saida: Path,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]], int]:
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

    # Só pontos da mesma composição de campos e abas entram em bursts, curvas e leitura de 48h (VERSAO_CAMPOS em
    # motor/comum.py). Os antigos ficam no arquivo, fora dos cálculos.
    comparaveis = [h for h in historico if int(h.get("versao_campos") or 1) == VERSAO_CAMPOS]

    # Detecta bursts comparando a rodada atual contra as últimas 14 rodadas (~42h) ANTES de empilhar a atual
    bursts: list[dict[str, Any]] = []
    janela_hist = comparaveis[-14:]
    if len(janela_hist) >= 6:
        for aba, rotulo_aba in (("youtube", "YouTube"), ("redes", "Telegram")):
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
                            "gatilho": _buscar_gatilho_burst(midias_enriq, aba, campo, pid),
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
                            "gatilho": None,
                        })

    bursts.sort(key=lambda b: -abs(b["z_score"]))

    novo_ponto = {
        "gerado_em": iso_agora,
        "versao_campos": VERSAO_CAMPOS,
        "pautas": snap_pautas,
        "atores_mencoes": atores_mencoes,
    }
    if historico and historico[-1].get("gerado_em") == iso_agora:
        historico[-1] = novo_ponto
        if comparaveis and comparaveis[-1].get("gerado_em") == iso_agora:
            comparaveis[-1] = novo_ponto
        else:
            comparaveis.append(novo_ponto)
    else:
        historico.append(novo_ponto)
        comparaveis.append(novo_ponto)
    historico = historico[-MAX_RODADAS_SERIE:]

    arq_serie.parent.mkdir(parents=True, exist_ok=True)
    arq_serie.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in historico) + "\n",
        encoding="utf-8",
    )

    ultimas = comparaveis[-40:]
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
                "rd_veic": round(float(rd_p.get("veiculos") or 0.0), 1),
            })
        series_ui[pid] = pts

    lead_lag = _calcular_resumo_lead_lag(series_ui)
    return bursts[:12], series_ui, lead_lag, len(comparaveis)


def _top_overperforming(midias_enriq: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retorna até 28 itens que mais superaram a própria linha de base (máx. 1 por conta, sem programas de grade)."""
    deb = [
        x for x in midias_enriq
        if x.get("tipo") == "debate" and not x.get("eh_programa_grade")
    ]
    ordenados = sorted(deb, key=lambda x: -float(x.get("over_score") or 0.0))
    vistos_conta: set[str] = set()
    politicos: list[dict[str, Any]] = []
    institucionais_imprensa: list[dict[str, Any]] = []

    for it in ordenados:
        ck = f"{it['rede']}:{it.get('conta') or it.get('canal')}"
        if ck in vistos_conta:
            continue
        vistos_conta.add(ck)
        card = {
            "rede": it["rede"],
            "campo": it.get("campo") or "veiculos",
            "canal": it.get("canal") or "",
            "conta": it.get("conta") or "",
            "titulo": limpar_espacos(it.get("titulo") or "", 145),
            "url": it.get("url") or "",
            "publicado_em": it.get("publicado_em") or "",
            "metrica": _fmt_metrica_humana(it),
            "baseline_canal": it.get("baseline_canal") or 0.0,
            "n_historico": it.get("n_historico_canal") or 0,
            "over_score": it.get("over_score") or 1.0,
            "pautas_nomes": it.get("pautas_nomes") or [],
        }
        if card["campo"] in ("esquerda", "centro", "direita"):
            if len(politicos) < 18:
                politicos.append(card)
        else:
            if len(institucionais_imprensa) < 10:
                institucionais_imprensa.append(card)
        if len(politicos) >= 18 and len(institucionais_imprensa) >= 10:
            break

    combinado = sorted([*politicos, *institucionais_imprensa], key=lambda x: -float(x["over_score"]))
    return combinado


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
    blindspots = _detectar_blindspots(assuntos_calibrados=assuntos_v2, todos_debate=todos_debate, pautas_nomes=pautas_nomes)
    bursts, series_pautas, lead_lag, n_rodadas_hist = _atualizar_serie_e_detectar_bursts(
        iso_agora, quadro_matriz, mencoes_completas, pautas_nomes, midias_enriq, destino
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
                "agrupamento_llm": "2_estagios_ancora_vinculo",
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
        "lead_lag": lead_lag,
    }
    gravar_json(destino / "analytics.json", pacote)
    print(
        f"[analytics] pronto: {len(assuntos_v2)} assuntos calibrados (pool={auditoria_pool['total_pool']}, "
        f"grade_filtrados={auditoria_pool['filtrados_programa_grade']}), "
        f"{len(bursts)} bursts, {len(blindspots)} blindspots, {n_rodadas_hist} rodadas na série."
    )
    return pacote
