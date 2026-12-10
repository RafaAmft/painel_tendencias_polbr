"""Testes do diagnóstico de YouTube, Kwai, TikTok e do orquestrador, sem rede: as respostas são simuladas."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from datetime import timedelta
from pathlib import Path
from unittest import mock

from motor import coletor_kwai, coletor_tiktok, coletor_youtube, rodar_ciclo
from motor.comum import agora_utc, iso_utc
from motor.diagnostico import resumir_cobertura, saude_por_diagnostico, separar_pausadas

REF = agora_utc()
CORTE = REF - timedelta(hours=72)
CANAL = {"handle": "canal1", "channel_id": "UCabcdef", "nome": "Canal 1", "grupo": "direita", "campo": "direita"}


def _http_erro(codigo: int, corpo: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("u", codigo, "erro", {}, io.BytesIO(corpo.encode()))


def _playlist(horas: list[float]) -> dict:
    return {"items": [
        {"snippet": {"title": f"Vídeo {i}", "description": ""},
         "contentDetails": {"videoId": f"v{i}", "videoPublishedAt": iso_utc(REF - timedelta(hours=h))}}
        for i, h in enumerate(horas)
    ]}


class TestYouTube(unittest.TestCase):
    def _canal(self, resposta=None, erro=None):
        alvo = mock.patch.object(coletor_youtube, "http_json", return_value=resposta, side_effect=erro)
        with alvo:
            return coletor_youtube._coletar_recentes_canal(CANAL, "chave", CORTE)

    def test_canal_ok_e_inativo(self) -> None:
        recentes, diag = self._canal(_playlist([3, 500]))
        self.assertEqual(len(recentes), 1)
        self.assertEqual(diag["descartados"], {"fora_janela": 1})
        _, diag = self._canal(_playlist([800, 900]))
        self.assertEqual(diag["itens"], 0)

    def test_cota_excedida(self) -> None:
        _, diag = self._canal(erro=_http_erro(403, '{"error":{"errors":[{"reason":"quotaExceeded"}]}}'))
        self.assertEqual(diag["status"], "cota_excedida")

    def test_canal_inexistente(self) -> None:
        _, diag = self._canal(erro=_http_erro(404, '{"error":{"errors":[{"reason":"playlistNotFound"}]}}'))
        self.assertEqual(diag["status"], "nao_encontrada")

    def test_coletar_status_finais(self) -> None:
        canais = [CANAL, {**CANAL, "handle": "canal2", "channel_id": "UCzzz", "nome": "Canal 2"}]

        def resposta(url, **_):
            if "playlistItems" in url:
                return _playlist([2]) if "UUabcdef" in url else _playlist([1000])
            return {"items": [{"id": "v0", "statistics": {"viewCount": "100"}, "snippet": {}}]}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(coletor_youtube, "PASTA_COLETA", Path(tmp)), \
                mock.patch.object(coletor_youtube, "ler_json", return_value=canais), \
                mock.patch.object(coletor_youtube, "http_json", side_effect=resposta), \
                mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": "x"}):
            pacote = coletor_youtube.coletar()
        status = {d["conta"]: d["status"] for d in pacote["diagnostico_contas"]}
        self.assertEqual(status, {"canal1": "ok", "canal2": "inativa"})
        self.assertEqual(pacote["saude_fonte"]["status"], "ok")
        self.assertIn("direita", pacote["cobertura"]["alertas"][0])

    def test_sem_chave_marca_fonte_degradada(self) -> None:
        with mock.patch.object(coletor_youtube, "ler_json", side_effect=[[CANAL], {"gerado_em": "x", "itens": [1]}]), \
                mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": ""}):
            pacote = coletor_youtube.coletar()
        self.assertEqual(pacote["saude_fonte"]["status"], "degradado")


class TestKwai(unittest.TestCase):
    PERFIL = {"conta": "perfil1", "nome": "Perfil 1", "grupo": "esquerda", "campo": "esquerda"}

    def _coletar(self, pagina=None, erro=None, cache=None):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "kwai_perfis").mkdir()
            if cache is not None:
                (pasta / "kwai_perfis" / "perfil1.json").write_text(json.dumps(cache))
            with mock.patch.object(coletor_kwai, "PASTA_CACHE", pasta), \
                    mock.patch.object(coletor_kwai, "PASTA_COLETA", pasta), \
                    mock.patch.object(coletor_kwai, "PASTA_CONFIG", pasta), \
                    mock.patch.object(coletor_kwai, "http_texto", return_value=pagina, side_effect=erro), \
                    mock.patch.dict("os.environ", {"KWAI_PAUSA_S": "0"}):
                (pasta / "fontes_kwai.json").write_text(json.dumps([self.PERFIL]))
                pacote = coletor_kwai.coletar()
        return pacote["diagnostico_contas"][0], pacote

    def test_pagina_sem_estado_e_extracao_falhou(self) -> None:
        diag, pacote = self._coletar(pagina="<html>captcha</html>")
        self.assertEqual(diag["status"], "extracao_falhou")
        self.assertEqual(diag["motivo_extracao"], "sem_estado_nuxt")
        self.assertEqual(diag["origem"], "rede")
        self.assertEqual(pacote["saude_fonte"]["status"], "falhou")

    def test_erro_de_rede_com_cache(self) -> None:
        ts = (REF - timedelta(hours=10)).timestamp()
        feed = [{"photo_id_str": "1", "timestamp": int((REF - timedelta(hours=12)).timestamp() * 1000), "caption": "oi"}]
        diag, _ = self._coletar(erro=TimeoutError("lento"), cache={"coletado_ts": ts, "feeds": feed})
        self.assertEqual(diag["origem"], "cache_apos_erro")
        self.assertEqual(diag["status"], "ok")
        self.assertIn("TimeoutError", diag["erro"])
        self.assertAlmostEqual(diag["cache_idade_h"], 10.0, delta=0.2)

    def test_perfil_inexistente_sem_cache(self) -> None:
        diag, _ = self._coletar(erro=_http_erro(404, "not found"))
        self.assertEqual(diag["status"], "nao_encontrada")


class TestTikTok(unittest.TestCase):
    def _coletar(self, anterior, resposta=None, erro=None, token="t"):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "fontes_tiktok.json").write_text(json.dumps({"perfis_campo": {"lulaoficial": "esquerda"}}))
            if anterior is not None:
                (pasta / "tiktok.json").write_text(json.dumps(anterior))
            with mock.patch.object(coletor_tiktok, "PASTA_COLETA", pasta), \
                    mock.patch.object(coletor_tiktok, "PASTA_CONFIG", pasta), \
                    mock.patch.object(coletor_tiktok, "http_json", return_value=resposta, side_effect=erro), \
                    mock.patch.dict("os.environ", {"APIFY_TOKEN": token}):
                return coletor_tiktok.coletar(forcar=True)

    def test_erro_401_reaproveita_dados_velhos_e_falha(self) -> None:
        velho = {"gerado_em": iso_utc(REF - timedelta(days=10)), "ultima_chamada_apify": iso_utc(REF - timedelta(days=10)),
                 "itens": [{"publicado_em": iso_utc(REF - timedelta(days=11))}]}
        pacote = self._coletar(velho, erro=_http_erro(401, "Unauthorized"))
        self.assertEqual(pacote["saude_fonte"]["status"], "falhou")
        self.assertEqual(pacote["diagnostico_fonte"]["origem"], "cache_apos_erro")
        self.assertEqual(pacote["diagnostico_fonte"]["http"], 401)
        self.assertEqual(pacote["diagnostico_fonte"]["itens_fora_janela_agora"], 1)

    def test_coleta_ok_conta_campo_padrao(self) -> None:
        linhas = [
            {"id": "1", "createTimeISO": iso_utc(REF - timedelta(hours=1)), "text": "a", "authorMeta": {"name": "lulaoficial"}},
            {"id": "2", "createTimeISO": iso_utc(REF - timedelta(hours=2)), "text": "b", "authorMeta": {"name": "desconhecido"}},
            {"id": "3", "createTimeISO": iso_utc(REF - timedelta(days=9)), "text": "c", "authorMeta": {"name": "x"}},
        ]
        pacote = self._coletar(None, resposta=linhas)
        diag = pacote["diagnostico_fonte"]
        self.assertEqual(pacote["saude_fonte"]["status"], "ok")
        self.assertEqual(diag["itens"], 2)
        self.assertEqual(diag["itens_campo_padrao"], 1)
        self.assertEqual(diag["descartados"]["fora_janela"], 1)


class TestSaudeEOrquestrador(unittest.TestCase):
    def test_saude_por_diagnostico(self) -> None:
        ok = {"status": "ok", "itens": 2}
        self.assertEqual(saude_por_diagnostico([ok, {"status": "inativa", "itens": 0}], "X")["status"], "ok")
        self.assertEqual(saude_por_diagnostico([{"status": "erro", "itens": 0}] * 3, "X")["status"], "falhou")
        self.assertEqual(saude_por_diagnostico([ok, {"status": "cota_excedida", "itens": 0}], "X")["status"], "degradado")

    def test_etapa_sem_excecao_mas_com_fonte_falha(self) -> None:
        pacotes: dict = {}
        etapa = rodar_ciclo._executar_etapa(
            "tiktok", lambda: {"itens": [1], "saude_fonte": {"status": "falhou", "motivo": "Apify 401"}}, pacotes
        )
        self.assertTrue(etapa["ok"])
        self.assertEqual(etapa["fonte"], "falhou")
        self.assertEqual(etapa["fonte_motivo"], "Apify 401")
        self.assertIn("tiktok", pacotes)

    def test_cobertura_ignora_pacote_de_rodada_anterior(self) -> None:
        inicio = REF
        pacotes = {
            "youtube": {"gerado_em": iso_utc(REF - timedelta(hours=5)), "cobertura": {"por_rede": {}}},
            "redes": {"gerado_em": iso_utc(REF + timedelta(seconds=5)), "cobertura": {"por_rede": {}, "alertas": []},
                      "diagnostico_contas": []},
            "tiktok": {"diagnostico_fonte": {"origem": "cache_apos_erro"}},
        }
        res = rodar_ciclo._cobertura_fontes(pacotes, inicio)
        self.assertEqual(sorted(res), ["redes", "tiktok"])


if __name__ == "__main__":
    unittest.main()


class TestContasPausadas(unittest.TestCase):
    def test_separar_pausadas(self) -> None:
        contas = [CANAL, {**CANAL, "handle": "parado", "ativo": False, "pausada_em": "2026-12-07", "motivo_pausa": "x"}]
        ativas, pausadas = separar_pausadas(contas, "YouTube")
        self.assertEqual([c["handle"] for c in ativas], ["canal1"])
        self.assertEqual(pausadas, [{"rede": "YouTube", "conta": "parado", "campo": "direita",
                                     "pausada_em": "2026-12-07", "motivo_pausa": "x"}])

    def test_campo_so_com_pausadas_continua_no_resumo_com_alerta(self) -> None:
        cob = resumir_cobertura([], pausadas=[{"rede": "Bluesky", "conta": "a", "campo": "direita"}])
        campo = cob["por_rede"]["Bluesky"]["por_campo"]["direita"]
        self.assertEqual(campo, {"monitoradas": 0, "entregaram": 0, "itens": 0, "pausadas": 1})
        self.assertEqual(cob["alertas"], ["Bluesky: campo 'direita' com 0 de 0 contas entregando itens (1 pausadas)"])

    def test_coletor_nao_le_conta_pausada(self) -> None:
        canais = [CANAL, {**CANAL, "handle": "parado", "channel_id": "UCparado", "ativo": False}]
        urls: list[str] = []

        def resposta(url, **_):
            urls.append(url)
            if "playlistItems" in url:
                return _playlist([2])
            return {"items": [{"id": "v0", "statistics": {"viewCount": "100"}, "snippet": {}}]}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(coletor_youtube, "PASTA_COLETA", Path(tmp)), \
                mock.patch.object(coletor_youtube, "ler_json", return_value=canais), \
                mock.patch.object(coletor_youtube, "http_json", side_effect=resposta), \
                mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": "x"}):
            pacote = coletor_youtube.coletar()
        self.assertFalse(any("UUparado" in u for u in urls))
        self.assertEqual([d["conta"] for d in pacote["diagnostico_contas"]], ["canal1"])
        self.assertEqual(pacote["pausadas"], 1)
        self.assertEqual(pacote["cobertura"]["por_rede"]["YouTube"]["pausadas"], 1)


class TestConfigContas(unittest.TestCase):
    """As listas reais: chaves obrigatórias, campos válidos, sem duplicatas e pausas com data e motivo."""

    def test_listas(self) -> None:
        from motor.comum import CAMPOS_ORDEM, PASTA_CONFIG
        for arquivo, chave in (("fontes_youtube.json", "handle"), ("fontes_kwai.json", "conta"), ("fontes_redes.json", "conta")):
            contas = json.loads((PASTA_CONFIG / arquivo).read_text(encoding="utf-8"))
            vistos = set()
            for c in contas:
                with self.subTest(arquivo=arquivo, conta=c.get(chave)):
                    self.assertIn(c["campo"], CAMPOS_ORDEM)
                    k = (c.get("rede"), c[chave].lower())
                    self.assertNotIn(k, vistos)
                    vistos.add(k)
                    if c.get("ativo", True) is False:
                        self.assertTrue(c.get("pausada_em") and c.get("motivo_pausa"))
                    else:
                        self.assertNotIn("pausada_em", c)
