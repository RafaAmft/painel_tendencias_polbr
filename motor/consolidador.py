"""Consolidador autoral: classifica todas as fontes em lote e gera quadro.json, redes.json e mercado.json."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from typing import Any

from .classificador import MODELO_GEMINI_PADRAO, ClassificadorAgenda
from .comum import (
    CAMPOS_ORDEM,
    PASTA_COLETA,
    PASTA_DADOS,
    PASTA_SAIDA,
    agora_utc,
    compara_lados,
    gravar_json,
    iso_utc,
    ler_json,
    limpar_espacos,
)

INSTRUCAO_ASSUNTOS = """Você é o editor-chefe de um observatório apartidário da agenda pública brasileira.
Receberá ~110 itens em alta nas últimas horas (YouTube, Kwai, TikTok, Bluesky, Telegram, X, Google Trends e Imprensa), cada um marcado com seu `campo` (`esquerda`, `direita`, `centro`, `religioso`, `instituicao` ou `veiculos`).
Agrupe os acontecimentos e embates concretos mais relevantes em **6 a 9 "Assuntos do Dia"**:
- **CONECTE OS CAMPOS:** sempre que canais de `esquerda`, `direita` ou `centro` estiverem reagindo, criticando ou defendendo o mesmo episódio/tema noticiado pela imprensa ou debatido nas redes, **inclua todos esses IDs juntos no mesmo assunto** para revelar como cada lado narra o mesmo fato!
- `assunto`: título claro e específico do episódio ou embate (4 a 10 palavras, ex.: "PEC da Segurança Pública e cotação de Alckmin", "Debate sobre fim da escala 6x1 na Câmara").
- `resumo`: 1 frase neutra descrevendo o centro da disputa ou notícia (máx. 145 caracteres).
- `pauta`: chave principal dentre: economia_fiscal, trabalho, seguranca_justica, clima_desastres, politica_institucional, educacao, saude_publica, costumes_redes, externa, desinformacao.
- `ids`: lista de inteiros dos itens de entrada que tratam desse mesmo assunto ou reagem a ele (mínimo 2 IDs por assunto; descarte itens isolados, futebol ou entretenimento).
- `enquadramentos`: objeto sintetizando em 1 frase curta e afiada (máx. 135 caracteres cada) COMO cada campo presente nos `ids` está narrando este fato (use "" para campos ausentes nos `ids`):
  - `esquerda`: tese, defesa ou crítica central nos itens com `campo="esquerda"` (ou "").
  - `direita`: tese, ataque ou foco central nos itens com `campo="direita"` (ou "").
  - `centro`: posicionamento nos itens com `campo="centro"` (ou "").
  - `religioso`: leitura dos líderes e canais religiosos nos itens com `campo="religioso"` (ou "").
  - `imprensa_institucional`: foco factual nos itens com `campo="veiculos"` ou `"instituicao"` (ou "").
- Proibido criar sacolões vagos como "Giro de notícias" e proibido inventar enquadramento de campo ausente nos `ids`.
- Retorne SOMENTE um array JSON válido: [{"assunto": "...", "resumo": "...", "pauta": "...", "ids": [0, 4, 12], "enquadramentos": {"esquerda": "...", "direita": "...", "centro": "", "religioso": "", "imprensa_institucional": "..."}}]"""


# Seleção que vai para o Gemini nos Assuntos do Dia (quadro 1)
TAMANHO_POOL = 115
MAX_POOL_POR_CONTA = 2


def _fmt_metrica_curta(item: dict[str, Any]) -> str:
    rede = item.get("rede") or ""
    vph = int(item.get("vph") or 0)
    if rede in ("YouTube", "Kwai", "TikTok") and vph > 0:
        return f"{vph:,}/h".replace(",", ".")
    if rede == "Telegram" and item.get("views"):
        return f"{int(item['views']):,} views".replace(",", ".")
    if rede == "Bluesky":
        likes = int(item.get("likes") or 0)
        return f"{likes:,} ♥".replace(",", ".")
    return str(item.get("volume") or "")


def _enriquecer_midia(itens: list[dict[str, Any]], clf: ClassificadorAgenda) -> list[dict[str, Any]]:
    saida: list[dict[str, Any]] = []
    for it in itens:
        res = clf.classificar(it.get("titulo") or "", [it.get("resumo") or ""] if it.get("resumo") else ())
        copia = dict(it)
        copia["tipo"] = res["tipo"]
        copia["pautas"] = res["pautas"]
        copia["pautas_nomes"] = [clf.pautas_nomes[p] for p in res["pautas"] if p in clf.pautas_nomes]
        copia["atores"] = [a["nome"] for a in res["atores"]]
        copia["atores_det"] = res["atores"]
        copia["fonte_classificacao"] = res["fonte"]
        saida.append(copia)
    return saida


def _construir_matriz_bloco(
    itens: list[dict[str, Any]],
    pautas_nomes: dict[str, str],
    usar_peso_vph: bool,
    rotulo_base: str,
) -> dict[str, Any]:
    debate = [x for x in itens if x.get("tipo") == "debate"]
    soma_campo_pauta: dict[str, Counter[str]] = defaultdict(Counter)
    totais_campo: Counter[str] = Counter()
    sem_pauta_campo: Counter[str] = Counter()
    exemplos_brutos: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for it in debate:
        campo = it.get("campo") if it.get("campo") in CAMPOS_ORDEM else "veiculos"
        peso = max(1, int(it.get("vph") or 0)) if usar_peso_vph else 1
        pautas = [p for p in (it.get("pautas") or []) if p in pautas_nomes]
        if not pautas:
            sem_pauta_campo[campo] += peso
            totais_campo[campo] += peso
            continue
        fatia_peso = peso / len(pautas)
        totais_campo[campo] += peso
        for pid in pautas:
            soma_campo_pauta[pid][campo] += fatia_peso
            exemplos_brutos[pid].append(it)

    linhas: list[dict[str, Any]] = []
    exemplos_finais: dict[str, list[dict[str, Any]]] = {}

    for pid, nome_pauta in pautas_nomes.items():
        linha: dict[str, Any] = {"id": pid, "nome": nome_pauta}
        for c in CAMPOS_ORDEM:
            denom = totais_campo[c]
            linha[c] = round((100.0 * soma_campo_pauta[pid][c] / denom), 1) if denom > 0 else 0.0
        linha["lacuna"] = round(linha["direita"] - linha["esquerda"], 1)
        linhas.append(linha)

        # Seleciona até 12 exemplos diversos (até 3 por campo, ordenados por impacto)
        por_c: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ex in sorted(exemplos_brutos[pid], key=lambda x: -(int(x.get("vph") or x.get("engajamento") or 0))):
            c_ex = ex.get("campo") if ex.get("campo") in CAMPOS_ORDEM else "veiculos"
            if len(por_c[c_ex]) < 3:
                por_c[c_ex].append({
                    "campo": c_ex,
                    "rede": ex.get("rede") or "",
                    "canal": ex.get("canal") or ex.get("conta") or "",
                    "titulo": limpar_espacos(ex.get("titulo") or "", 135),
                    "url": ex.get("url") or "",
                    "metrica": _fmt_metrica_curta(ex),
                    "peso_ord": int(ex.get("vph") or ex.get("engajamento") or 0),
                })
        lista_ex = [item for sub in por_c.values() for item in sub]
        lista_ex.sort(key=lambda x: -x["peso_ord"])
        for item in lista_ex:
            item.pop("peso_ord", None)
        exemplos_finais[pid] = lista_ex[:12]

    linhas.sort(key=lambda r: -sum(r[c] for c in CAMPOS_ORDEM))
    metrica_txt = "% da atenção (views/hora)" if usar_peso_vph else "% das publicações"
    resumo_sub = f"{rotulo_base} · {len(debate)} itens de debate · {metrica_txt} dentro de cada campo."
    return {
        "subtitulo": resumo_sub,
        "total_debate": len(debate),
        "linhas": linhas,
        "exemplos": exemplos_finais,
    }


def _selecionar_pool_assuntos(
    yt: list[dict[str, Any]],
    curtos: list[dict[str, Any]],
    redes: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    x_cl: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reúne pool ampliado (~115 itens fortes e diversos de todas as fontes) para Assuntos do Dia."""
    pool: list[dict[str, Any]] = []
    vistos: set[str] = set()

    def adicionar(campo: str, rede: str, canal: str, titulo: str, url: str, peso: int, metrica: str, pautas: list[str], atores: list[str]) -> None:
        limpo = limpar_espacos(titulo, 150)
        if len(limpo) < 5:
            return
        chave = limpo.lower()[:72]
        if chave in vistos:
            return
        vistos.add(chave)
        pool.append({
            "campo": campo if campo in CAMPOS_ORDEM else "veiculos",
            "rede": rede,
            "canal": canal,
            "titulo": limpo,
            "url": url,
            "peso": int(peso),
            "metrica": metrica,
            "pautas": pautas,
            "atores": atores,
        })

    def melhores(itens: list[dict[str, Any]], peso: Any, n: int) -> list[dict[str, Any]]:
        """Os `n` itens de maior peso, com no máximo MAX_POOL_POR_CONTA por conta."""
        por_conta: Counter[str] = Counter()
        saida: list[dict[str, Any]] = []
        for it in sorted(itens, key=lambda x: -peso(x)):
            conta = str(it.get("conta") or it.get("canal") or "")
            if por_conta[conta] >= MAX_POOL_POR_CONTA:
                continue
            por_conta[conta] += 1
            saida.append(it)
            if len(saida) >= n:
                break
        return saida

    def vph(x: dict[str, Any]) -> int:
        return int(x.get("vph") or 0)

    # 1. YouTube: até 10 mais fortes por campo (5 para religiosos), até 55 itens
    tetos_yt = {"religioso": 5}
    por_campo_yt: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in yt:
        if v.get("tipo") == "debate" and v.get("pautas"):
            por_campo_yt[v.get("campo") or "veiculos"].append(v)
    for c in CAMPOS_ORDEM:
        for v in melhores(por_campo_yt[c], vph, tetos_yt.get(c, 10)):
            adicionar(c, "YouTube", v["canal"], v["titulo"], v["url"], v["vph"], _fmt_metrica_curta(v), v["pautas"], v["atores"])

    # 2. Kwai + TikTok: top 20 vídeos de debate (as duas medem views por hora)
    curtos_deb = [v for v in curtos if v.get("tipo") == "debate" and v.get("pautas")]
    for v in melhores(curtos_deb, vph, 20):
        adicionar(v["campo"], v["rede"], v["canal"], v["titulo"], v["url"], v["vph"], _fmt_metrica_curta(v), v["pautas"], v["atores"])

    # 3. Bluesky + Telegram: 10 vagas para cada rede, ranqueadas dentro da própria rede. O engajamento do Telegram são
    # views (milhares) e o do Bluesky, curtidas e reposts (dezenas): num ranking único o Bluesky não entrava. Vaga que
    # uma rede não preenche passa para a outra.
    redes_deb = [p for p in redes if p.get("tipo") == "debate" and p.get("pautas")]

    def engaj(x: dict[str, Any]) -> int:
        return int(x.get("engajamento") or x.get("vph") or 0)

    por_rede_txt = {r: melhores([p for p in redes_deb if p.get("rede") == r], engaj, 20) for r in ("Bluesky", "Telegram")}
    vagas = {r: min(10, len(v)) for r, v in por_rede_txt.items()}
    sobra = 20 - sum(vagas.values())
    for r in vagas:
        extra = min(sobra, len(por_rede_txt[r]) - vagas[r])
        vagas[r] += extra
        sobra -= extra
    for r, lista in por_rede_txt.items():
        for p in lista[:vagas[r]]:
            adicionar(p["campo"], p["rede"], p["canal"], p["titulo"], p["url"], engaj(p), _fmt_metrica_curta(p), p["pautas"], p["atores"])

    # 4. Manchetes de Imprensa (top 15 políticas/econômicas), antes dos termos soltos, para não caírem no corte
    for m in manchetes_cl[:15]:
        if m.get("tipo") == "debate" and m.get("pautas"):
            adicionar("veiculos", "Imprensa", m["veiculo"], m["titulo"], m["url"], 300, m["veiculo"], m["pautas"], m["atores"])

    # 5. Google Trends + X Brasil (debate): termos em alta, os primeiros a sair se o pool passar do tamanho
    for g in google_cl:
        if g.get("tipo") == "debate":
            tit = f"{g['termo']} — {g['manchete']}" if g.get("manchete") else g["termo"]
            adicionar("veiculos", "Google Trends", g.get("veiculo") or "Trends BR", tit, g["url"], 500, g["volume"], g["pautas"], g["atores"])
    for x in x_cl[:15]:
        if x.get("tipo") == "debate":
            adicionar("veiculos", "X", "Trending BR", x["termo"], x["url"], int(x.get("posts_num") or 100), x["volume"], x["pautas"], x["atores"])

    return pool[:TAMANHO_POOL]


def _composicao_pool(pool: list[dict[str, Any]]) -> dict[str, Any]:
    """Quantos itens de cada rede e de cada campo foram para o Gemini, e de quantas contas."""
    return {
        "itens": len(pool),
        "contas": len({(it["rede"], it["canal"]) for it in pool}),
        "por_rede": dict(Counter(it["rede"] for it in pool).most_common()),
        "por_campo": dict(Counter(it["campo"] for it in pool).most_common()),
    }


def _montar_enquadramentos_seguros(
    enq_bruto: Any,
    itens_ordenados: list[dict[str, Any]],
    por_campo: Counter[str],
) -> dict[str, str]:
    """Garante que só existam enquadramentos de campos realmente presentes nos itens do assunto."""
    bruto = enq_bruto if isinstance(enq_bruto, dict) else {}

    def primeiro_titulo(campos_alvo: tuple[str, ...]) -> str:
        for it in itens_ordenados:
            if it["campo"] in campos_alvo:
                return limpar_espacos(it["titulo"], 135)
        return ""

    saida: dict[str, str] = {}
    regras = (
        ("esquerda", ("esquerda",)),
        ("direita", ("direita",)),
        ("centro", ("centro",)),
        ("religioso", ("religioso",)),
        ("imprensa_institucional", ("veiculos", "instituicao")),
    )
    for chave_enq, campos_alvo in regras:
        qtd = sum(por_campo[c] for c in campos_alvo)
        if qtd <= 0:
            continue
        texto_llm = limpar_espacos(str(bruto.get(chave_enq) or ""), 140)
        saida[chave_enq] = texto_llm or primeiro_titulo(campos_alvo)
    return saida


def _assuntos_fallback_local(pool: list[dict[str, Any]], pautas_nomes: dict[str, str]) -> list[dict[str, Any]]:
    """Agrupamento determinístico caso GEMINI_API_KEY não esteja configurada."""
    por_ator_pauta: dict[tuple[str, str], list[int]] = defaultdict(list)
    for idx, it in enumerate(pool):
        pid = (it.get("pautas") or ["politica_institucional"])[0]
        ator = (it.get("atores") or [""])[0]
        if ator:
            por_ator_pauta[(ator, pid)].append(idx)

    usados: set[int] = set()
    clusters: list[tuple[str, str, list[int]]] = []
    for (ator, pid), ids in sorted(por_ator_pauta.items(), key=lambda kv: -len(kv[1])):
        livres = [i for i in ids if i not in usados]
        if len(livres) >= 2 and pid in pautas_nomes:
            usados.update(livres)
            clusters.append((f"{ator} — {pautas_nomes[pid]}", pid, livres))

    por_pauta: dict[str, list[int]] = defaultdict(list)
    for idx, it in enumerate(pool):
        if idx in usados:
            continue
        pid = (it.get("pautas") or ["politica_institucional"])[0]
        if pid in pautas_nomes:
            por_pauta[pid].append(idx)

    for pid, ids in sorted(por_pauta.items(), key=lambda kv: -len(kv[1])):
        if len(ids) >= 2:
            clusters.append((f"Em debate: {pautas_nomes[pid]}", pid, ids))

    saida: list[dict[str, Any]] = []
    for titulo_assunto, pid, ids in clusters:
        itens = sorted((pool[i] for i in ids), key=lambda x: -x["peso"])
        por_campo = Counter(it["campo"] for it in itens)
        redes = list(dict.fromkeys(it["rede"] for it in itens))
        saida.append({
            "assunto": titulo_assunto[:90],
            "resumo": itens[0]["titulo"][:145],
            "pauta": pid,
            "pauta_nome": pautas_nomes[pid],
            "total_itens": len(itens),
            "campos": {c: por_campo[c] for c in CAMPOS_ORDEM if por_campo[c]},
            "enquadramentos": _montar_enquadramentos_seguros({}, itens, por_campo),
            "redes": redes,
            "itens": [
                {k: it[k] for k in ("campo", "rede", "canal", "titulo", "url", "metrica")}
                for it in itens[:10]
            ],
        })
    saida.sort(key=lambda a: (-(len(a["campos"]) >= 2), -a["total_itens"]))
    return saida[:8]


def _gerar_assuntos_do_dia(pool: list[dict[str, Any]], pautas_nomes: dict[str, str]) -> list[dict[str, Any]]:
    if len(pool) < 4:
        return []
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return _assuntos_fallback_local(pool, pautas_nomes)

    modelo = (os.environ.get("GEMINI_MODEL") or MODELO_GEMINI_PADRAO).strip()
    entrada = [
        {"id": i, "campo": c["campo"], "rede": c["rede"], "texto": c["titulo"]}
        for i, c in enumerate(pool)
    ]
    qs = urllib.parse.urlencode({"key": api_key})
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?{qs}"
    corpo = {
        "systemInstruction": {"parts": [{"text": INSTRUCAO_ASSUNTOS}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(entrada, ensure_ascii=False)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    arr: list[Any] | None = None
    for tentativa in range(3):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=55) as resp:
                bruto = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(bruto["candidates"][0]["content"]["parts"][0]["text"])
            if isinstance(parsed, list):
                arr = parsed
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and tentativa < 2:
                time.sleep(6 * (tentativa + 1))
                continue
            print(f"[consolidador] aviso agrupamento Gemini HTTP {exc.code}; usando agrupamento local.")
            break
        except Exception as exc:  # noqa: BLE001
            print(f"[consolidador] aviso agrupamento Gemini falhou ({exc}); usando agrupamento local.")
            break
    if not arr:
        return _assuntos_fallback_local(pool, pautas_nomes)

    assuntos: list[dict[str, Any]] = []
    for row in arr:
        if not isinstance(row, dict):
            continue
        nome = limpar_espacos(str(row.get("assunto") or ""), 95)
        resumo = limpar_espacos(str(row.get("resumo") or ""), 150)
        pid = str(row.get("pauta") or "").strip().lower()
        if pid not in pautas_nomes:
            pid = "politica_institucional"
        ids_validos: list[int] = []
        for raw_id in row.get("ids") or []:
            try:
                ix = int(raw_id)
                if 0 <= ix < len(pool) and ix not in ids_validos:
                    ids_validos.append(ix)
            except (ValueError, TypeError):
                continue
        if not nome or len(ids_validos) < 2:
            continue
        itens = sorted((pool[i] for i in ids_validos), key=lambda x: -x["peso"])
        por_campo = Counter(it["campo"] for it in itens)
        redes = list(dict.fromkeys(it["rede"] for it in itens))
        assuntos.append({
            "assunto": nome,
            "resumo": resumo,
            "pauta": pid,
            "pauta_nome": pautas_nomes[pid],
            "total_itens": len(itens),
            "campos": {c: por_campo[c] for c in CAMPOS_ORDEM if por_campo[c]},
            "enquadramentos": _montar_enquadramentos_seguros(row.get("enquadramentos"), itens, por_campo),
            "redes": redes,
            "itens": [
                {k: it[k] for k in ("campo", "rede", "canal", "titulo", "url", "metrica")}
                for it in itens[:10]
            ],
        })

    if not assuntos:
        return _assuntos_fallback_local(pool, pautas_nomes)

    assuntos.sort(key=lambda a: (-(len(a["campos"]) >= 2), -a["total_itens"]))
    return assuntos[:10]


def _calcular_atores_evidencia(todos_debate: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calcula a fatia percentual de menções de cada ator dentro de cada campo (evita viés de escala entre redes)."""
    mencoes_campo_ator: dict[str, Counter[str]] = defaultdict(Counter)
    total_itens_campo: Counter[str] = Counter()

    for it in todos_debate:
        campo = it.get("campo") if it.get("campo") in CAMPOS_ORDEM else "veiculos"
        total_itens_campo[campo] += 1
        for nome_ator in set(it.get("atores") or []):
            mencoes_campo_ator[nome_ator][campo] += 1

    ranking: list[dict[str, Any]] = []
    for nome_ator, cont_c in mencoes_campo_ator.items():
        if sum(cont_c.values()) < 2:
            continue
        reg: dict[str, Any] = {"nome": nome_ator, "mencoes_brutas": int(sum(cont_c.values()))}
        soma_pct = 0.0
        for c in CAMPOS_ORDEM:
            denom = total_itens_campo[c]
            pct = round((100.0 * cont_c[c] / denom), 1) if denom > 0 else 0.0
            reg[c] = pct
            soma_pct += pct
        reg["indice_presenca"] = round(soma_pct, 1)
        ranking.append(reg)

    ranking.sort(key=lambda a: (-a["indice_presenca"], -a["mencoes_brutas"]))
    return ranking[:12]


def _montar_pulso(
    yt_cl: list[dict[str, Any]],
    curtos_cl: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    x_cl: list[dict[str, Any]],
    pautas_nomes: dict[str, str],
) -> list[dict[str, Any]]:
    pulso: list[dict[str, Any]] = []

    # Top picos de velocidade no YouTube (debate/serviço)
    for v in yt_cl[:6]:
        if v.get("tipo") == "fora":
            continue
        pid = (v.get("pautas") or [""])[0]
        pulso.append({
            "fonte": "YouTube Pico",
            "campo": v.get("campo") or "veiculos",
            "tipo": v.get("tipo") or "debate",
            "termo": limpar_espacos(v["titulo"], 95),
            "detalhe": v["canal"],
            "metrica": _fmt_metrica_curta(v),
            "pauta": pid,
            "pauta_nome": pautas_nomes.get(pid, ""),
            "url": v["url"],
        })

    # Top curtos (Kwai / TikTok)
    for v in curtos_cl[:4]:
        if v.get("tipo") == "fora":
            continue
        pid = (v.get("pautas") or [""])[0]
        pulso.append({
            "fonte": v["rede"],
            "campo": v.get("campo") or "veiculos",
            "tipo": v.get("tipo") or "debate",
            "termo": limpar_espacos(v["titulo"], 95),
            "detalhe": v["canal"],
            "metrica": _fmt_metrica_curta(v),
            "pauta": pid,
            "pauta_nome": pautas_nomes.get(pid, ""),
            "url": v["url"],
        })

    # Google Trends BR
    for g in google_cl[:10]:
        if g.get("tipo") == "fora":
            continue
        pid = (g.get("pautas") or [""])[0]
        pulso.append({
            "fonte": "Google Trends",
            "campo": "veiculos",
            "tipo": g.get("tipo") or "debate",
            "termo": g["termo"],
            "detalhe": g.get("manchete") or g.get("veiculo") or "Busca em alta",
            "metrica": g["volume"],
            "pauta": pid,
            "pauta_nome": pautas_nomes.get(pid, ""),
            "url": g["url"],
        })

    # X Brasil
    for x in x_cl[:10]:
        if x.get("tipo") == "fora":
            continue
        pid = (x.get("pautas") or [""])[0]
        pulso.append({
            "fonte": "X Brasil",
            "campo": "veiculos",
            "tipo": x.get("tipo") or "debate",
            "termo": x["termo"],
            "detalhe": "Trending Topics BR",
            "metrica": x["volume"],
            "pauta": pid,
            "pauta_nome": pautas_nomes.get(pid, ""),
            "url": x["url"],
        })

    return pulso[:24]


def consolidar(etapas_execucao: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    ref = agora_utc()
    clf = ClassificadorAgenda()

    yt_raw = (ler_json(PASTA_COLETA / "youtube.json") or {}).get("itens") or []
    kwai_raw = (ler_json(PASTA_COLETA / "kwai.json") or {}).get("itens") or []
    tiktok_raw = (ler_json(PASTA_COLETA / "tiktok.json") or {}).get("itens") or []
    redes_raw = (ler_json(PASTA_COLETA / "redes.json") or {}).get("itens") or []
    sinais_raw = ler_json(PASTA_COLETA / "sinais.json") or {}
    mercado_raw = ler_json(PASTA_COLETA / "mercado.json") or {}

    google_raw = sinais_raw.get("google_trends") or []
    x_raw = sinais_raw.get("x_trends") or []
    manchetes_raw = mercado_raw.get("manchetes") or []

    # Pré-aquece o cache do Gemini em lote para todos os textos da rodada de uma só vez
    lote_textos: list[str | tuple[str, list[str]]] = []
    for it in [*yt_raw, *kwai_raw, *tiktok_raw, *redes_raw]:
        resumo = it.get("resumo") or ""
        lote_textos.append((it.get("titulo") or "", [resumo] if resumo else []))
    for g in google_raw:
        lote_textos.append((g.get("termo") or "", g.get("contexto") or []))
    for x in x_raw:
        lote_textos.append(x.get("termo") or "")
    for m in manchetes_raw:
        lote_textos.append((m.get("titulo") or "", [m.get("resumo") or ""]))

    clf.preparar_lote(lote_textos)

    yt_cl = _enriquecer_midia(yt_raw, clf)
    kwai_cl = _enriquecer_midia(kwai_raw, clf)
    tiktok_cl = _enriquecer_midia(tiktok_raw, clf)
    redes_cl = _enriquecer_midia(redes_raw, clf)
    curtos_cl = sorted([*kwai_cl, *tiktok_cl], key=lambda x: -int(x.get("vph") or 0))

    google_cl: list[dict[str, Any]] = []
    for g in google_raw:
        r = clf.classificar(g.get("termo") or "", g.get("contexto") or [])
        google_cl.append({**g, "tipo": r["tipo"], "pautas": r["pautas"], "atores": [a["nome"] for a in r["atores"]]})

    x_cl: list[dict[str, Any]] = []
    for x in x_raw:
        r = clf.classificar(x.get("termo") or "")
        x_cl.append({**x, "tipo": r["tipo"], "pautas": r["pautas"], "atores": [a["nome"] for a in r["atores"]]})

    manchetes_cl: list[dict[str, Any]] = []
    for m in manchetes_raw:
        r = clf.classificar(m.get("titulo") or "", [m.get("resumo") or ""])
        manchetes_cl.append({
            **m,
            "tipo": r["tipo"],
            "pautas": r["pautas"],
            "pautas_nomes": [clf.pautas_nomes[p] for p in r["pautas"] if p in clf.pautas_nomes],
            "atores": [a["nome"] for a in r["atores"]],
        })

    # 1. Quadro Principal (/)
    pool_assuntos = _selecionar_pool_assuntos(yt_cl, curtos_cl, redes_cl, google_cl, x_cl, manchetes_cl)
    composicao_pool = _composicao_pool(pool_assuntos)
    print(f"[consolidador] pool dos assuntos: {composicao_pool}")
    assuntos = _gerar_assuntos_do_dia(pool_assuntos, clf.pautas_nomes)

    todos_debate = [
        x for x in [*yt_cl, *curtos_cl, *redes_cl, *manchetes_cl]
        if x.get("tipo") == "debate"
    ]

    etapas = etapas_execucao or []
    etapas_ok = sum(1 for e in etapas if e.get("ok"))
    resumo_clf = clf.resumo_operacional()

    quadro = {
        "meta": {
            "gerado_em": iso_utc(ref),
            "ritmo_horas": 3,
            "versao_taxonomia": clf.versao_taxonomia,
            "etapas_ok": etapas_ok,
            "etapas_total": len(etapas),
            "volumes": {
                "youtube": len(yt_cl),
                "kwai": len(kwai_cl),
                "tiktok": len(tiktok_cl),
                "bluesky": sum(1 for r in redes_cl if r["rede"] == "Bluesky"),
                "telegram": sum(1 for r in redes_cl if r["rede"] == "Telegram"),
                "google_trends": len(google_cl),
                "x_trends": len(x_cl),
                "imprensa": len(manchetes_cl),
            },
            "classificador": resumo_clf,
            "composicao_pool_assuntos": composicao_pool,
        },
        "pautas_oficiais": [{"id": k, "nome": v} for k, v in clf.pautas_nomes.items()],
        "assuntos": assuntos,
        "matriz": {
            "youtube": _construir_matriz_bloco(yt_cl, clf.pautas_nomes, True, "YouTube (72h)"),
            "curtos": _construir_matriz_bloco(curtos_cl, clf.pautas_nomes, True, "Kwai + TikTok (72h)"),
            "redes": _construir_matriz_bloco(
                [r for r in redes_cl if compara_lados(r)], clf.pautas_nomes, False,
                "Telegram + Bluesky só de veículos e instituições (72h; o Bluesky não tem direita nem centro ativos)",
            ),
        },
        "pulso": _montar_pulso(yt_cl, curtos_cl, google_cl, x_cl, clf.pautas_nomes),
        "atores": _calcular_atores_evidencia(todos_debate),
    }
    gravar_json(PASTA_SAIDA / "quadro.json", quadro)

    # 2. Linha do Tempo Unificada de Redes (/redes/)
    # Equilibra até 600 itens recentes mantendo diversidade entre as 5 plataformas
    por_plataforma: dict[str, list[dict[str, Any]]] = {
        "YouTube": sorted(yt_cl, key=lambda x: x["publicado_em"], reverse=True)[:180],
        "Kwai": sorted(kwai_cl, key=lambda x: x["publicado_em"], reverse=True)[:110],
        "TikTok": sorted(tiktok_cl, key=lambda x: x["publicado_em"], reverse=True)[:90],
        "Bluesky": [r for r in redes_cl if r["rede"] == "Bluesky"][:140],
        "Telegram": [r for r in redes_cl if r["rede"] == "Telegram"][:140],
    }
    linha_tempo: list[dict[str, Any]] = []
    for lista_p in por_plataforma.values():
        for item in lista_p:
            linha_tempo.append({
                "rede": item["rede"],
                "id": item["id"],
                "campo": item.get("campo") or "veiculos",
                "canal": item.get("canal") or item.get("conta") or "",
                "conta": item.get("conta") or "",
                "titulo": item["titulo"],
                "url": item["url"],
                "publicado_em": item["publicado_em"],
                "metrica": _fmt_metrica_curta(item),
                "vph": int(item.get("vph") or 0),
                "views": int(item.get("views") or 0),
                "likes": int(item.get("likes") or 0),
                "tipo": item.get("tipo") or "fora",
                "pautas": item.get("pautas") or [],
                "pautas_nomes": item.get("pautas_nomes") or [],
                "atores": item.get("atores") or [],
            })
    linha_tempo.sort(key=lambda x: x["publicado_em"], reverse=True)

    contagem_redes = Counter(x["rede"] for x in linha_tempo)
    contagem_campos = Counter(x["campo"] for x in linha_tempo)
    redes_saida = {
        "gerado_em": iso_utc(ref),
        "total_itens": len(linha_tempo),
        "por_rede": dict(contagem_redes),
        "por_campo": dict(contagem_campos),
        "pautas_oficiais": [{"id": k, "nome": v} for k, v in clf.pautas_nomes.items()],
        "itens": linha_tempo[:600],
    }
    gravar_json(PASTA_SAIDA / "redes.json", redes_saida)

    # 3. Painel de Mercado & Imprensa (/mercado/)
    mercado_saida = {
        "gerado_em": iso_utc(ref),
        "temas_disponiveis": mercado_raw.get("temas_disponiveis") or [],
        "indicadores": mercado_raw.get("indicadores") or [],
        "manchetes": manchetes_cl[:75],
        "fontes_status": mercado_raw.get("fontes_status") or [],
    }
    gravar_json(PASTA_SAIDA / "mercado.json", mercado_saida)

    # 4. Retrato compacto de arquivo histórico (dados/arquivo/YYYY-MM-DD/HHMM.json)
    pasta_arq = PASTA_DADOS / "arquivo" / ref.strftime("%Y-%m-%d")
    retrato = {
        "gerado_em": iso_utc(ref),
        "volumes": quadro["meta"]["volumes"],
        "assuntos": [
            {
                "assunto": a["assunto"],
                "pauta": a["pauta"],
                "total_itens": a["total_itens"],
                "campos": a["campos"],
                "enquadramentos": a.get("enquadramentos") or {},
            }
            for a in assuntos
        ],
        "matriz_youtube": quadro["matriz"]["youtube"]["linhas"],
        "matriz_curtos": quadro["matriz"]["curtos"]["linhas"],
        "matriz_redes": quadro["matriz"]["redes"]["linhas"],
        "atores": quadro["atores"],
        "indicadores": [
            {"id": i["id"], "valor": i["valor"], "variacao": i["variacao"]}
            for i in mercado_saida["indicadores"]
        ],
    }
    gravar_json(pasta_arq / f"{ref.strftime('%H%M')}.json", retrato)

    # 6. Em alta no X (/x/ -> polbr/x.json), versão sem a API do X
    try:
        from .painel_x import gerar_painel_x

        gerar_painel_x(
            ref_iso=iso_utc(ref),
            x_cl=x_cl,
            yt_cl=yt_cl,
            curtos_cl=curtos_cl,
            redes_cl=redes_cl,
            google_cl=google_cl,
            manchetes_cl=manchetes_cl,
            pautas_nomes=clf.pautas_nomes,
            destino=PASTA_SAIDA,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[consolidador] aviso no painel do X ({type(exc).__name__}: {exc})")

    # 5. Painel Paralelo de Analytics Acadêmico (/analytics/ -> polbr/analytics.json)
    try:
        from .analytics import gerar_painel_analytics

        gerar_painel_analytics(
            ref_dt=ref,
            pautas_nomes=clf.pautas_nomes,
            yt_cl=yt_cl,
            kwai_cl=kwai_cl,
            tiktok_cl=tiktok_cl,
            redes_cl=redes_cl,
            google_cl=google_cl,
            x_cl=x_cl,
            manchetes_cl=manchetes_cl,
            quadro_matriz=quadro["matriz"],
            pasta_saida=PASTA_SAIDA,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[consolidador] aviso em analytics paralelo ({type(exc).__name__}: {exc})")

    print(
        f"[consolidador] pronto: {len(assuntos)} assuntos (pool={len(pool_assuntos)}), "
        f"redes={len(redes_saida['itens'])}, mercado={len(mercado_saida['indicadores'])} ind/{len(mercado_saida['manchetes'])} notícias."
    )
    return quadro


if __name__ == "__main__":
    consolidar()
