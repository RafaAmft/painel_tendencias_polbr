"""Utilitários compartilhados de HTTP, tempo, texto e persistência atômica em JSON."""
from __future__ import annotations

import html
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
PASTA_CONFIG = RAIZ / "config"
PASTA_DADOS = RAIZ / "dados"
PASTA_CACHE = PASTA_DADOS / "cache"
PASTA_COLETA = PASTA_DADOS / "coleta"
PASTA_SAIDA = PASTA_DADOS / "saida"

CAMPOS_ORDEM = ("esquerda", "direita", "centro", "religioso", "instituicao", "veiculos")
# Campos políticos comparados entre si ("lados"). Religiosos, instituições e veículos ficam fora da comparação.
CAMPOS_LADOS = ("esquerda", "direita", "centro")
# Redes onde só um lado está presente: os itens de esquerda/direita/centro delas não entram nas comparações entre
# lados por rede, senão a diferença entre lados seria diferença entre plataformas. No Bluesky não há direita nem centro
# ativos (docs/AUDITORIA.md, revisão de 07/12/2026).
REDES_SEM_COMPARACAO_LADOS = ("Bluesky",)
# Muda quando a composição dos campos ou das abas muda; pontos de série de versões diferentes não se comparam.
VERSAO_CAMPOS = 2


def compara_lados(item: dict[str, Any]) -> bool:
    """False para itens de um lado político vindos de rede sem comparação entre lados (hoje, o Bluesky)."""
    return not (item.get("rede") in REDES_SEM_COMPARACAO_LADOS and item.get("campo") in CAMPOS_LADOS)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    alvo = dt or agora_utc()
    return alvo.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(valor: str) -> datetime | None:
    if not valor:
        return None
    texto = valor.strip()
    try:
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        dt = datetime.fromisoformat(texto)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def normalizar_ascii(texto: str) -> str:
    """Remove acentos, converte para minúsculas e achata espaços."""
    bruto = html.unescape(str(texto or ""))
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFKD", bruto) if not unicodedata.combining(ch)
    )
    # Preserva palavras coladas em hashtags (#Escala6x1 -> #escala6x1) mas separa camelCase básico
    limpo = re.sub(r"([a-z])([A-Z])", r"\1 \2", sem_acento)
    return " ".join(limpo.lower().split())


def limpar_espacos(texto: str, limite: int = 0) -> str:
    limpo = " ".join(html.unescape(str(texto or "")).split())
    if limite > 0 and len(limpo) > limite:
        return limpo[: limite - 1].rstrip() + "…"
    return limpo


def ler_json(caminho: Path, padrao: Any = None) -> Any:
    try:
        return json.loads(Path(caminho).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return padrao


def gravar_json(caminho: Path, dados: Any, indent: int | None = None) -> None:
    destino = Path(caminho)
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = destino.with_suffix(destino.suffix + ".tmp")
    conteudo = json.dumps(dados, ensure_ascii=False, indent=indent)
    temporario.write_text(conteudo + "\n", encoding="utf-8")
    temporario.replace(destino)


def http_bytes(
    url: str,
    *,
    metodo: str = "GET",
    corpo: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    tentativas: int = 2,
) -> bytes:
    cabecalhos = {"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"}
    if headers:
        cabecalhos.update(headers)
    ultimo_erro: Exception | None = None
    for idx in range(max(1, tentativas)):
        try:
            req = urllib.request.Request(url, data=corpo, headers=cabecalhos, method=metodo)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            ultimo_erro = exc
            if exc.code == 429 and idx + 1 < tentativas:
                time.sleep(4.0 * (idx + 1))
                continue
            if exc.code in (500, 502, 503, 504) and idx + 1 < tentativas:
                time.sleep(2.0 * (idx + 1))
                continue
            raise
        except Exception as exc:  # noqa: BLE001
            ultimo_erro = exc
            if idx + 1 < tentativas:
                time.sleep(1.5 * (idx + 1))
                continue
            raise
    if ultimo_erro:
        raise ultimo_erro
    return b""


def http_texto(url: str, **kwargs: Any) -> str:
    dados = http_bytes(url, **kwargs)
    return dados.decode("utf-8", errors="replace")


def http_json(url: str, **kwargs: Any) -> Any:
    cab = dict(kwargs.pop("headers", None) or {})
    cab.setdefault("Accept", "application/json")
    dados = http_bytes(url, headers=cab, **kwargs)
    return json.loads(dados.decode("utf-8", errors="replace"))


def env_int(nome: str, padrao: int) -> int:
    try:
        return int(os.environ.get(nome, "").strip() or padrao)
    except ValueError:
        return padrao


def env_float(nome: str, padrao: float) -> float:
    try:
        return float(os.environ.get(nome, "").strip() or padrao)
    except ValueError:
        return padrao
