"""Classificador híbrido de agenda pública (Gemini em lote + cache SHA-1 + fallback regex + atores)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable

from .comum import (
    PASTA_CACHE,
    PASTA_CONFIG,
    agora_utc,
    env_int,
    gravar_json,
    ler_json,
    limpar_espacos,
    normalizar_ascii,
)

VERSAO_PROMPT = 3
TAMANHO_LOTE = 50
PAUSA_ENTRE_LOTES_S = 1.5
TTL_CACHE_DIAS = 14
MODELO_GEMINI_PADRAO = "gemini-3.5-flash-lite"
TETO_CHAMADAS_DIA_PADRAO = 120

TIPOS_VALIDOS = ("debate", "servico", "fora")

INSTRUCAO_GEMINI = """Você classifica conteúdos curtos do debate público digital brasileiro (vídeos, posts, buscas e manchetes).
Para cada item de entrada (`id` e `texto`), retorne um objeto com:
- `id`: mesmo inteiro recebido
- `tipo`: "debate", "servico" ou "fora"
- `pautas`: array com 0, 1 ou até 2 chaves válidas dentre:
  1. "economia_fiscal": política fiscal, juros/Selic, inflação, dólar, impostos, reforma tributária, Bolsa Família, Fazenda, Banco Central, bancos e mercado em debate.
  2. "trabalho": escala 6x1/5x2, jornada, salário mínimo, CLT, INSS, previdência, greves, sindicatos, TST, 13º.
  3. "seguranca_justica": STF, PGR, PF, prisões, operações policiais, anistia, 8 de janeiro, crime organizado, facções, PEC da Segurança, investigações.
  4. "clima_desastres": enchentes, temporais, alertas severos, queimadas, seca, desastres ambientais, previsão do tempo.
  5. "politica_institucional": governo federal, Congresso, partidos, eleições, pesquisas, articulação política, ministérios, lideranças políticas.
  6. "educacao": MEC, ENEM, ENADE, universidades, escolas públicas, Pé-de-Meia, piso docente.
  7. "saude_publica": SUS, UBS, vacinação, dengue, Anvisa, hospitais públicos, Farmácia Popular.
  8. "costumes_redes": regulação das redes, big techs, liberdade de expressão/censura, aborto, armas, pautas comportamentais.
  9. "externa": geopolítica, EUA/Trump, China, Argentina/Milei, Venezuela, BRICS, Mercosul, tarifas e conflitos internacionais.
  10. "desinformacao": fake news, boatos virais, deepfakes, checagem de fatos.

CRITÉRIOS:
- `debate`: política, políticas públicas, economia debatida, decisões judiciais/policiais de repercussão, geopolítica, falas ou buscas sobre atores políticos.
- `servico`: consulta utilitária pura do cidadão (cotação seca, calendário de pagamento, previsão do tempo factual, como consultar benefício).
- `fora`: futebol/esporte, religião/oração cotidiana, fofoca/reality show, entretenimento puro ou sessão institucional genérica sem pauta ("Sessão Plenária", "Corte Especial"). Se `fora`, retorne `pautas: []`.
- Quando houver pauta setorial combinada com disputa política/governamental explícita, atribua até 2 pautas.
- Responda SOMENTE um JSON array válido: [{"id": 0, "tipo": "debate", "pautas": ["economia_fiscal"]}]"""


def chave_item(texto: str, extras: Iterable[str] = ()) -> str:
    partes = [normalizar_ascii(texto)]
    for ex in list(extras or ())[:5]:
        norm = normalizar_ascii(ex)
        if norm:
            partes.append(norm)
    bruto = f"v{VERSAO_PROMPT}|" + " | ".join(partes)
    return hashlib.sha1(bruto.encode("utf-8")).hexdigest()[:16]


def montar_texto_lote(texto: str, extras: Iterable[str] = ()) -> str:
    principal = limpar_espacos(texto, 420)
    rels = [limpar_espacos(x, 80) for x in list(extras or ())[:5] if str(x or "").strip()]
    return f"{principal} [contexto: {', '.join(rels)}]" if rels else principal


class ClassificadorAgenda:
    """Combina classificação em lote via Gemini com extração de atores e fallback por regras."""

    def __init__(
        self,
        arq_taxonomia: Path | None = None,
        arq_cache: Path | None = None,
        api_key: str | None = None,
        modelo: str | None = None,
        teto_chamadas_dia: int | None = None,
    ) -> None:
        self.arq_taxonomia = Path(arq_taxonomia or (PASTA_CONFIG / "taxonomia.json"))
        self.arq_cache = Path(arq_cache or (PASTA_CACHE / "llm_classificador.json"))
        self.taxonomia = ler_json(self.arq_taxonomia, {})
        self.versao_taxonomia = int(self.taxonomia.get("versao") or 1)

        self.pautas_nomes: dict[str, str] = {
            pid: info["nome"] for pid, info in (self.taxonomia.get("pautas") or {}).items()
        }
        self.pautas_validas = tuple(self.pautas_nomes.keys())

        self._compilar_regras()

        chave_amb = os.environ.get("GEMINI_API_KEY", "")
        self.api_key = (api_key if api_key is not None else chave_amb).strip()
        self.modelo = (modelo or os.environ.get("GEMINI_MODEL") or MODELO_GEMINI_PADRAO).strip()
        self.teto_dia = (
            teto_chamadas_dia
            if teto_chamadas_dia is not None
            else env_int("GEMINI_MAX_CHAMADAS_DIA", TETO_CHAMADAS_DIA_PADRAO)
        )

        self._cache = self._ler_cache()
        self._modificado = False
        self._avisou_teto = False
        self.metricas_sessao = {"hits": 0, "misses": 0, "chamadas": 0, "novos": 0, "erros": 0}

    def _compilar_regras(self) -> None:
        self._re_pautas: dict[str, tuple[list[re.Pattern[str]], set[str]]] = {}
        for pid, dados in (self.taxonomia.get("pautas") or {}).items():
            amb = set(dados.get("ambiguos") or [])
            padroes = [re.compile(p) for p in (dados.get("termos") or [])]
            self._re_pautas[pid] = (padroes, amb)

        self._re_servico = [re.compile(p) for p in (self.taxonomia.get("servico_padroes") or [])]
        self._re_fora = [re.compile(p) for p in (self.taxonomia.get("fora_padroes") or [])]

        self._atores = []
        for ator in self.taxonomia.get("atores") or []:
            regs = [re.compile(p) for p in (ator.get("termos") or [])]
            self._atores.append({
                "nome": ator["nome"],
                "grupo": ator.get("grupo", "veiculos"),
                "campo": ator.get("campo", "veiculos"),
                "regs": regs,
            })

    @property
    def llm_ativo(self) -> bool:
        return bool(self.api_key)

    def _dia_utc(self) -> str:
        return agora_utc().strftime("%Y-%m-%d")

    def _ler_cache(self) -> dict[str, Any]:
        dados = ler_json(self.arq_cache)
        if isinstance(dados, dict) and isinstance(dados.get("itens"), dict):
            dados.setdefault("uso_diario", {})
            return dados
        return {"versao": VERSAO_PROMPT, "modelo": self.modelo, "itens": {}, "uso_diario": {}}

    def salvar_cache(self) -> None:
        if not self._modificado:
            return
        limite = (agora_utc() - timedelta(days=TTL_CACHE_DIAS)).strftime("%Y-%m-%d")
        itens = self._cache["itens"]
        expirados = [
            k for k, v in itens.items()
            if (v.get("em") or "") < limite or v.get("v") != VERSAO_PROMPT
        ]
        for k in expirados:
            del itens[k]
        uso = self._cache["uso_diario"]
        for d in [dia for dia in uso if dia < limite]:
            del uso[d]
        self._cache["versao"] = VERSAO_PROMPT
        self._cache["modelo"] = self.modelo
        gravar_json(self.arq_cache, self._cache)
        self._modificado = False

    def _chamadas_hoje(self) -> int:
        return int(self._cache["uso_diario"].get(self._dia_utc(), {}).get("chamadas", 0))

    def _somar_uso(self, chamadas: int = 0, itens: int = 0, erros: int = 0) -> None:
        dia = self._dia_utc()
        reg = self._cache["uso_diario"].setdefault(dia, {"chamadas": 0, "itens": 0, "erros": 0})
        reg["chamadas"] += chamadas
        reg["itens"] += itens
        reg["erros"] += erros
        self._modificado = True

    def _requisitar_lote_gemini(self, lote: list[dict[str, Any]]) -> dict[int, dict[str, Any]] | None:
        qs = urllib.parse.urlencode({"key": self.api_key})
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.modelo}:generateContent?{qs}"
        corpo_json = {
            "systemInstruction": {"parts": [{"text": INSTRUCAO_GEMINI}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(lote, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        payload = json.dumps(corpo_json, ensure_ascii=False).encode("utf-8")

        for tent in range(3):
            try:
                req = urllib.request.Request(
                    url,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=45) as resp:
                    bruto = json.loads(resp.read().decode("utf-8"))
                texto_resp = bruto["candidates"][0]["content"]["parts"][0]["text"]
                lista = json.loads(texto_resp)
                if not isinstance(lista, list):
                    return None
                saida: dict[int, dict[str, Any]] = {}
                for item in lista:
                    if not isinstance(item, dict) or "id" not in item:
                        continue
                    tipo = str(item.get("tipo") or "").strip().lower()
                    if tipo not in TIPOS_VALIDOS:
                        continue
                    pautas_brutas = item.get("pautas") or []
                    if isinstance(pautas_brutas, str):
                        pautas_brutas = [pautas_brutas]
                    pautas_limpas: list[str] = []
                    for p in pautas_brutas:
                        chave_p = str(p).strip().lower()
                        if chave_p in self.pautas_nomes and chave_p not in pautas_limpas:
                            pautas_limpas.append(chave_p)
                    if tipo == "fora":
                        pautas_limpas = []
                    saida[int(item["id"])] = {"tipo": tipo, "pautas": pautas_limpas[:2]}
                return saida
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and tent < 2:
                    time.sleep(15 * (tent + 1))
                    continue
                if exc.code in (500, 502, 503, 504) and tent < 2:
                    time.sleep(6 * (tent + 1))
                    continue
                detalhe = " ".join(exc.read().decode("utf-8", errors="replace").split())[:220]
                print(f"[classificador] aviso HTTP {exc.code}: {detalhe}")
                return None
            except Exception as exc:  # noqa: BLE001
                if tent == 0:
                    time.sleep(2)
                    continue
                print(f"[classificador] aviso ({type(exc).__name__}: {str(exc)[:120]})")
                return None
        return None

    def preparar_lote(self, entradas: Iterable[str | tuple[str, Iterable[str]]]) -> int:
        """Pré-classifica todos os textos inéditos em lotes de 50 no Gemini."""
        if not self.llm_ativo:
            return 0
        pendentes: dict[str, str] = {}
        for ent in entradas:
            texto, extras = (ent[0], ent[1]) if isinstance(ent, tuple) else (ent, ())
            if not str(texto or "").strip():
                continue
            k = chave_item(texto, extras)
            atual = self._cache["itens"].get(k)
            if (atual and atual.get("v") == VERSAO_PROMPT) or k in pendentes:
                continue
            pendentes[k] = montar_texto_lote(texto, extras)

        if not pendentes:
            return 0

        chaves = list(pendentes.keys())
        dia = self._dia_utc()
        novos = 0
        chamadas_rodada = 0
        erros_consecutivos = 0

        for ini in range(0, len(chaves), TAMANHO_LOTE):
            if self._chamadas_hoje() >= self.teto_dia:
                if not self._avisou_teto:
                    print(f"[classificador] teto diário atingido ({self.teto_dia}); usando regras locais")
                    self._avisou_teto = True
                break
            if chamadas_rodada > 0 and PAUSA_ENTRE_LOTES_S > 0:
                time.sleep(PAUSA_ENTRE_LOTES_S)

            fatia = chaves[ini : ini + TAMANHO_LOTE]
            lote = [{"id": idx, "texto": pendentes[k]} for idx, k in enumerate(fatia)]
            self.metricas_sessao["chamadas"] += 1
            chamadas_rodada += 1

            resposta = self._requisitar_lote_gemini(lote)
            if resposta is None:
                self.metricas_sessao["erros"] += 1
                self._somar_uso(chamadas=1, erros=1)
                erros_consecutivos += 1
                if erros_consecutivos >= 2:
                    break
                continue

            erros_consecutivos = 0
            self._somar_uso(chamadas=1, itens=len(resposta))
            for idx, k in enumerate(fatia):
                if idx in resposta:
                    self._cache["itens"][k] = {
                        "tipo": resposta[idx]["tipo"],
                        "pautas": resposta[idx]["pautas"],
                        "em": dia,
                        "v": VERSAO_PROMPT,
                    }
                    novos += 1
            self.metricas_sessao["novos"] += len(resposta)

        self.salvar_cache()
        if novos:
            print(
                f"[classificador] +{novos} itens via {self.modelo} em {chamadas_rodada} lotes "
                f"(cache={len(self._cache['itens'])}, dia={self._chamadas_hoje()}/{self.teto_dia})"
            )
        return novos

    def extrair_atores(self, texto: str, extras: Iterable[str] = ()) -> list[dict[str, str]]:
        alvo = normalizar_ascii(" ".join([str(texto or ""), *[str(x) for x in (extras or ())]]))
        if not alvo:
            return []
        encontrados: list[dict[str, str]] = []
        for ator in self._atores:
            if any(reg.search(alvo) for reg in ator["regs"]):
                encontrados.append({
                    "nome": ator["nome"],
                    "grupo": ator["grupo"],
                    "campo": ator["campo"],
                })
        return encontrados

    def classificar_regras(self, texto: str, extras: Iterable[str] = ()) -> dict[str, Any]:
        """Fallback determinístico por expressões regulares quando o LLM não está ativo."""
        norm_principal = normalizar_ascii(texto)
        norm_completo = normalizar_ascii(" ".join([str(texto or ""), *[str(x) for x in (extras or ())]]))
        if not norm_completo:
            return {"tipo": "fora", "pautas": [], "fonte": "regras"}

        if any(reg.search(norm_principal) for reg in self._re_fora):
            return {"tipo": "fora", "pautas": [], "fonte": "regras"}

        atores = self.extrair_atores(texto, extras)
        tem_ator = bool(atores)

        pautas_fortes: list[str] = []
        pautas_ambiguas: list[str] = []
        for pid, (padroes, ambiguos) in self._re_pautas.items():
            bateu_forte = False
            bateu_amb = False
            for reg in padroes:
                if reg.search(norm_completo):
                    if reg.pattern in ambiguos:
                        bateu_amb = True
                    else:
                        bateu_forte = True
                        break
            if bateu_forte:
                pautas_fortes.append(pid)
            elif bateu_amb:
                pautas_ambiguas.append(pid)

        pautas = list(pautas_fortes)
        if not pautas and pautas_ambiguas and tem_ator:
            pautas.extend(pautas_ambiguas[:1])
        if not pautas and tem_ator:
            pautas.append("politica_institucional")

        eh_servico = any(reg.search(norm_principal) for reg in self._re_servico)
        tipo = "servico" if eh_servico else ("debate" if (pautas or tem_ator) else "fora")
        return {"tipo": tipo, "pautas": pautas[:2], "fonte": "regras"}

    def classificar(self, texto: str, extras: Iterable[str] = ()) -> dict[str, Any]:
        """Retorna `{tipo, pautas, atores, fonte}` consultando primeiro o cache do Gemini."""
        atores = self.extrair_atores(texto, extras)
        k = chave_item(texto, extras)
        hit = self._cache["itens"].get(k)
        if hit and hit.get("v") == VERSAO_PROMPT:
            self.metricas_sessao["hits"] += 1
            return {
                "tipo": hit["tipo"],
                "pautas": list(hit["pautas"]),
                "atores": atores,
                "fonte": "llm",
            }
        self.metricas_sessao["misses"] += 1
        base = self.classificar_regras(texto, extras)
        base["atores"] = atores
        return base

    def resumo_operacional(self) -> dict[str, Any]:
        dia = self._dia_utc()
        uso_hoje = self._cache["uso_diario"].get(dia, {"chamadas": 0, "itens": 0, "erros": 0})
        return {
            "llm_ativo": self.llm_ativo,
            "modelo": self.modelo if self.llm_ativo else "regras-locais",
            "versao_prompt": VERSAO_PROMPT,
            "versao_taxonomia": self.versao_taxonomia,
            "cache_itens": len(self._cache["itens"]),
            "uso_hoje": uso_hoje,
            "teto_chamadas_dia": self.teto_dia,
            "sessao": dict(self.metricas_sessao),
        }
