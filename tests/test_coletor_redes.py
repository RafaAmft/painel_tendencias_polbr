"""Testes do diagnóstico por conta do coletor de redes (Bluesky e Telegram), sem rede: as respostas são simuladas."""
from __future__ import annotations

import io
import unittest
import urllib.error
from datetime import timedelta
from unittest import mock

from motor import coletor_redes
from motor.comum import agora_utc, iso_utc

REF = agora_utc()
CORTE = REF - timedelta(hours=coletor_redes.JANELA_HORAS)
ATOR_BSKY = {"rede": "Bluesky", "conta": "fulano.bsky.social", "nome": "Fulano", "grupo": "esquerda", "campo": "esquerda"}
ATOR_TG = {"rede": "Telegram", "conta": "canal", "nome": "Canal", "grupo": "direita", "campo": "direita"}


def _post_bsky(horas_atras: float, texto: str = "texto do post", repost: bool = False) -> dict:
    quando = iso_utc(REF - timedelta(hours=horas_atras))
    entrada = {"post": {
        "uri": f"at://did:plc:x/app.bsky.feed.post/{int(horas_atras * 10)}",
        "author": {"handle": "fulano.bsky.social"},
        "record": {"text": texto, "createdAt": quando},
        "indexedAt": quando,
    }}
    if repost:
        entrada["reason"] = {"$type": "app.bsky.feed.defs#reasonRepost", "indexedAt": quando}
    return entrada


def _bsky(feed: list[dict]) -> tuple[list, dict]:
    with mock.patch.object(coletor_redes, "http_json", return_value={"feed": feed}):
        return coletor_redes._coletar_bluesky(ATOR_BSKY, CORTE, REF)


def _pagina_tg(horas: list[float], com_texto: bool = True) -> str:
    blocos = []
    for i, h in enumerate(horas):
        texto = '<div class="tgme_widget_message_text">mensagem</div>' if com_texto else ""
        blocos.append(
            f'<div class="tgme_widget_message_wrap"><div data-post="canal/{i}">{texto}'
            f'<time datetime="{iso_utc(REF - timedelta(hours=h))}"></time></div></div>'
        )
    return '<div class="tgme_channel_info"></div>' + "".join(blocos)


def _tg(pagina: str) -> tuple[list, dict]:
    with mock.patch.object(coletor_redes, "http_texto", return_value=pagina):
        return coletor_redes._coletar_telegram(ATOR_TG, CORTE, REF)


class TestDiagnosticoBluesky(unittest.TestCase):
    def test_conta_ok(self) -> None:
        itens, diag = _bsky([_post_bsky(2), _post_bsky(30), _post_bsky(200)])
        self.assertEqual(len(itens), 2)
        self.assertEqual(diag["status"], "ok")
        self.assertEqual(diag["descartados"]["fora_janela"], 1)
        self.assertEqual(diag["ultimo_post_h"], 2.0)

    def test_inativa(self) -> None:
        itens, diag = _bsky([_post_bsky(24 * 200)])
        self.assertEqual(itens, [])
        self.assertEqual(diag["status"], "inativa")
        self.assertGreater(diag["ultimo_post_h"], 24 * 199)

    def test_vazia(self) -> None:
        _, diag = _bsky([])
        self.assertEqual(diag["status"], "vazia")

    def test_so_reposts(self) -> None:
        _, diag = _bsky([_post_bsky(1, repost=True), _post_bsky(3, repost=True)])
        self.assertEqual(diag["status"], "so_reposts")

    def test_sem_texto(self) -> None:
        _, diag = _bsky([_post_bsky(1, texto="")])
        self.assertEqual(diag["status"], "sem_texto")

    def test_limite_de_15_posts(self) -> None:
        itens, diag = _bsky([_post_bsky(h) for h in range(1, 16)])
        self.assertEqual(len(itens), 15)
        self.assertEqual(diag["status"], "ok_limite")

    def test_perfil_inexistente(self) -> None:
        erro = urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(b'{"error":"InvalidRequest","message":"Profile not found"}'))
        with mock.patch.object(coletor_redes, "http_json", side_effect=erro):
            itens, diag = coletor_redes._coletar_bluesky(ATOR_BSKY, CORTE, REF)
        self.assertEqual(itens, [])
        self.assertEqual(diag["status"], "nao_encontrada")
        self.assertEqual(diag["http"], 400)

    def test_erro_de_rede(self) -> None:
        with mock.patch.object(coletor_redes, "http_json", side_effect=TimeoutError("timed out")):
            _, diag = coletor_redes._coletar_bluesky(ATOR_BSKY, CORTE, REF)
        self.assertEqual(diag["status"], "erro")
        self.assertIn("TimeoutError", diag["erro"])


class TestDiagnosticoTelegram(unittest.TestCase):
    def test_canal_ok(self) -> None:
        itens, diag = _tg(_pagina_tg([500, 10, 2]))
        self.assertEqual(len(itens), 2)
        self.assertEqual(diag["status"], "ok")

    def test_pagina_inteira_na_janela(self) -> None:
        _, diag = _tg(_pagina_tg([20, 10, 2]))
        self.assertEqual(diag["status"], "ok_limite")

    def test_inativo(self) -> None:
        _, diag = _tg(_pagina_tg([2000, 1000]))
        self.assertEqual(diag["status"], "inativa")

    def test_so_midia(self) -> None:
        _, diag = _tg(_pagina_tg([5], com_texto=False))
        self.assertEqual(diag["status"], "sem_texto")

    def test_sem_previa_publica(self) -> None:
        _, diag = _tg('<div class="tgme_page"><a href="tg://resolve?domain=canal">Abrir</a></div>')
        self.assertEqual(diag["status"], "nao_encontrada")


class TestResumoCobertura(unittest.TestCase):
    def test_alerta_quando_campo_tem_poucas_fontes(self) -> None:
        diags = [
            {"rede": "Bluesky", "campo": "esquerda", "status": "ok", "itens": 5},
            {"rede": "Bluesky", "campo": "esquerda", "status": "ok", "itens": 3},
            {"rede": "Bluesky", "campo": "direita", "status": "inativa", "itens": 0},
            {"rede": "Bluesky", "campo": "direita", "status": "nao_encontrada", "itens": 0},
        ]
        res = coletor_redes.resumir_cobertura(diags, minimo_campo=2)
        bsky = res["por_rede"]["Bluesky"]
        self.assertEqual(bsky["entregaram"], 2)
        self.assertEqual(bsky["itens"], 8)
        self.assertEqual(bsky["por_campo"]["direita"], {"monitoradas": 2, "entregaram": 0, "itens": 0, "pausadas": 0})
        self.assertEqual(len(res["alertas"]), 1)
        self.assertIn("direita", res["alertas"][0])


if __name__ == "__main__":
    unittest.main()
