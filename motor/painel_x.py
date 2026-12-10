"""Painel "Em alta no X" (versão gratuita, sem a API do X).

Parte dos termos em alta no X Brasil (trends24, ver `coletor_sinais.py`) e responde, para cada um:
- **o que é:** uma linha escrita pelo Gemini **só** a partir de trechos que mencionam o termo nas outras fontes do
  painel (manchetes, Google Trends, YouTube, Kwai, TikTok, Bluesky e Telegram). Sem trecho, a explicação fica vazia e
  o termo é marcado `sem_contexto`: nada é inventado a partir do nome do termo;
- **se é político:** a classificação do classificador da rodada (`tipo` debate/servico/fora e pautas);
- **quem mais fala dele fora do X:** contagem das menções por rede e por campo. Não é quem puxa o assunto **no X**:
  isso só a API do X diria (posts e autores).

Saída: `dados/saida/x.json`, servida em `/api/x` e desenhada em `/x/`.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any

from .classificador import MODELO_GEMINI_PADRAO
from .comum import PASTA_SAIDA, gravar_json, iso_utc, limpar_espacos

MAX_FONTES_TERMO = 5  # trechos guardados (e enviados ao Gemini) por termo
_PALAVRAS_VAZIAS = {
    "the", "and", "com", "para", "por", "dos", "das", "que", "uma", "não", "nao", "mais", "sem", "sobre", "ate",
}

INSTRUCAO_X = """Você é o editor de um observatório apartidário da agenda pública brasileira.
Receberá termos em alta no X (Twitter) Brasil. Cada termo traz `trechos`: títulos e posts de OUTRAS fontes (imprensa,
YouTube, Bluesky, Telegram, Google Trends) que mencionam o termo nas últimas horas.

Para cada termo, devolva:
- `id`: o mesmo id recebido.
- `explicacao`: 1 frase neutra (máx. 140 caracteres) dizendo do que se trata, baseada SOMENTE nos `trechos`.
  Se os trechos não deixam claro do que se trata, ou falam de outra coisa que só tem o mesmo nome, devolva "".
  Nunca use conhecimento próprio sobre o termo nem adivinhe pelo nome.
- `trechos_conferem`: true se os trechos realmente tratam do mesmo assunto do termo em alta; false se for só
  coincidência de palavras.

Retorne SOMENTE um JSON array válido: [{"id": 0, "explicacao": "...", "trechos_conferem": true}]"""


def _normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFD", str(texto or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


# Palavras de slogan que não identificam o assunto (#ForaLula, #STFVergonha): ficam fora da busca parcial
_PALAVRAS_DE_ORDEM = {
    "fora", "viva", "vergonha", "abaixo", "chega", "queremos", "somos", "todos", "apoio", "contra", "volta",
    "fica", "basta", "ja", "agora", "sim", "nao", "brasil", "povo",
}
_CONECTIVOS = "da|de|do|das|dos|na|no|nas|nos|em|e|com|pra|para|contra|sem"


def tokens_termo(termo: str) -> list[str]:
    """Palavras de busca de um termo em alta. Separa hashtags em CamelCase (#PECdaSeguranca -> PEC da Seguranca,
    #STFVergonha -> STF Vergonha) e guarda siglas de 2 letras em maiúsculas (PT, PL)."""
    t = re.sub(r"[#@_]", " ", termo or "")
    t = re.sub(rf"(?<=[A-Z])(?=(?:{_CONECTIVOS})[A-Z0-9])", " ", t)  # sigla + conectivo: PECda -> PEC da
    t = re.sub(r"(?<=[a-zà-ÿ]{2})(?=[A-Z0-9])|(?<=[A-Z])(?=[A-Z][a-zà-ÿ])", " ", t)
    toks = []
    for peca in re.findall(r"[A-Za-zÀ-ÿ0-9]+", t):
        n = _normalizar(peca)
        if (len(n) >= 3 and n not in _PALAVRAS_VAZIAS) or (len(n) == 2 and peca.isupper()):
            toks.append(n)
    return list(dict.fromkeys(toks))


def menciona(tokens: list[str], texto: str) -> bool:
    """Todas as palavras do termo aparecem no texto como palavras inteiras."""
    if not tokens:
        return False
    alvo = f" {' '.join(re.findall(r'[a-z0-9]+', _normalizar(texto)))} "
    return all(f" {t} " in alvo for t in tokens)


def _fontes_da_rodada(
    yt_cl: list[dict[str, Any]],
    curtos_cl: list[dict[str, Any]],
    redes_cl: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Todos os textos da rodada num formato só: rede, canal, campo, texto, url e peso para ordenar."""
    fontes: list[dict[str, Any]] = []
    for m in manchetes_cl:
        fontes.append({"rede": "Imprensa", "canal": m.get("veiculo") or "Imprensa", "campo": "veiculos",
                       "texto": m.get("titulo") or "", "url": m.get("url") or "", "peso": 1_000_000})
    for g in google_cl:
        txt = " — ".join(x for x in (g.get("termo"), g.get("manchete")) if x)
        fontes.append({"rede": "Google Trends", "canal": g.get("veiculo") or "Google Trends", "campo": "veiculos",
                       "texto": txt, "url": g.get("url") or "", "peso": 900_000})
    for it in [*yt_cl, *curtos_cl, *redes_cl]:
        fontes.append({"rede": it.get("rede") or "", "canal": it.get("canal") or it.get("conta") or "",
                       "campo": it.get("campo") or "veiculos", "texto": it.get("titulo") or "",
                       "url": it.get("url") or "", "peso": int(it.get("vph") or it.get("engajamento") or 0)})
    return [f for f in fontes if f["texto"]]


def _ecos(termo: str, fontes: list[dict[str, Any]]) -> dict[str, Any]:
    toks = tokens_termo(termo)
    achados = [f for f in fontes if menciona(toks, f["texto"])]
    busca = "termo_inteiro"
    if not achados and len(toks) >= 2:
        # Hashtags de palavra de ordem (#ForaLula) quase nunca aparecem inteiras fora do X: tenta a palavra mais longa.
        # O Gemini confere depois se os trechos tratam do mesmo assunto (trechos_conferem).
        candidatas = [t for t in toks if t not in _PALAVRAS_DE_ORDEM and not t.isdigit()]
        principal = max(candidatas, key=len) if candidatas else ""
        if len(principal) >= 4:
            achados = [f for f in fontes if menciona([principal], f["texto"])]
            busca = f"parcial:{principal}"
    achados.sort(key=lambda f: -f["peso"])
    # trechos variados: no máximo 2 por rede antes de completar
    escolhidos: list[dict[str, Any]] = []
    por_rede: Counter[str] = Counter()
    for f in achados:
        if por_rede[f["rede"]] < 2:
            escolhidos.append(f)
            por_rede[f["rede"]] += 1
        if len(escolhidos) >= MAX_FONTES_TERMO:
            break
    return {
        "busca": busca,
        "mencoes": len(achados),
        "contas": len({(f["rede"], f["canal"]) for f in achados}),
        "por_rede": dict(Counter(f["rede"] for f in achados).most_common()),
        "por_campo": dict(Counter(f["campo"] for f in achados).most_common()),
        "fontes": [
            {k: (limpar_espacos(f[k], 140) if k == "texto" else f[k]) for k in ("rede", "canal", "campo", "texto", "url")}
            for f in escolhidos
        ],
    }


def _explicar_com_gemini(termos: list[dict[str, Any]]) -> dict[int, dict[str, Any]] | None:
    """Uma chamada para todos os termos com trechos. None sem chave ou em falha (o painel sai sem explicações)."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    entrada = [
        {"id": i, "termo": t["termo"], "trechos": [f["texto"] for f in t["ecos"]["fontes"]]}
        for i, t in enumerate(termos) if t["ecos"]["fontes"]
    ]
    if not api_key or not entrada:
        return None
    modelo = (os.environ.get("GEMINI_MODEL") or MODELO_GEMINI_PADRAO).strip()
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?"
           + urllib.parse.urlencode({"key": api_key}))
    payload = json.dumps({
        "systemInstruction": {"parts": [{"text": INSTRUCAO_X}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(entrada, ensure_ascii=False)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }, ensure_ascii=False).encode("utf-8")
    for tentativa in range(3):
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=50) as resp:
                bruto = json.loads(resp.read().decode("utf-8"))
            lista = json.loads(bruto["candidates"][0]["content"]["parts"][0]["text"])
            return {int(x["id"]): x for x in lista if isinstance(x, dict) and "id" in x}
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and tentativa < 2:
                time.sleep(7 * (tentativa + 1))
                continue
            print(f"[painel_x] aviso Gemini HTTP {exc.code}")
            return None
        except Exception as exc:  # noqa: BLE001
            if tentativa < 2:
                time.sleep(3)
                continue
            print(f"[painel_x] aviso Gemini ({type(exc).__name__}: {exc})")
            return None
    return None


def gerar_painel_x(
    *,
    ref_iso: str | None = None,
    x_cl: list[dict[str, Any]],
    yt_cl: list[dict[str, Any]],
    curtos_cl: list[dict[str, Any]],
    redes_cl: list[dict[str, Any]],
    google_cl: list[dict[str, Any]],
    manchetes_cl: list[dict[str, Any]],
    pautas_nomes: dict[str, str],
    destino: Any = None,
) -> dict[str, Any]:
    fontes = _fontes_da_rodada(yt_cl, curtos_cl, redes_cl, google_cl, manchetes_cl)
    termos: list[dict[str, Any]] = []
    for x in x_cl:
        termos.append({
            "posicao": x.get("posicao"),
            "termo": x.get("termo") or "",
            "volume": x.get("volume") or "",
            "url": x.get("url") or "",
            "aparicoes_recentes": x.get("aparicoes_recentes") or 1,
            "tipo": x.get("tipo") or "",
            "politico": x.get("tipo") == "debate" and bool(x.get("pautas")),
            "pautas": [{"id": p, "nome": pautas_nomes.get(p, p)} for p in (x.get("pautas") or [])],
            "atores": x.get("atores") or [],
            "ecos": _ecos(x.get("termo") or "", fontes),
        })

    respostas = _explicar_com_gemini(termos)
    for i, t in enumerate(termos):
        r = (respostas or {}).get(i) or {}
        confere = r.get("trechos_conferem") is not False
        explicacao = limpar_espacos(str(r.get("explicacao") or ""), 150) if confere else ""
        if not t["ecos"]["fontes"]:
            t["contexto"] = "sem_contexto"
        elif respostas is None or not r:
            t["contexto"] = "nao_explicado"  # há trechos, mas o Gemini não respondeu
        elif not confere:
            t["contexto"] = "coincidencia"  # trechos com as mesmas palavras, mas sobre outra coisa
            t["ecos"] = {**t["ecos"], "fontes": []}
        else:
            t["contexto"] = "com_contexto" if explicacao else "sem_contexto"
        t["explicacao"] = explicacao

    resumo = {
        "termos": len(termos),
        "politicos": sum(1 for t in termos if t["politico"]),
        "por_contexto": dict(Counter(t["contexto"] for t in termos).most_common()),
        "explicados_pelo_gemini": respostas is not None,
    }
    pacote = {
        "gerado_em": ref_iso or iso_utc(),
        "fonte_termos": "trends24.in (X Brasil)",
        "metodo": "gratuito: contexto tirado das outras fontes do painel; sem posts do X",
        "resumo": resumo,
        "termos": termos,
    }
    gravar_json((destino or PASTA_SAIDA) / "x.json", pacote)
    print(f"[painel_x] {resumo['termos']} termos, {resumo['politicos']} políticos; contexto {resumo['por_contexto']}")
    return pacote
