"""Painel "Em alta no X" (versão gratuita): busca do termo nas outras fontes e regras contra explicação inventada."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motor import painel_x


def _termo(termo: str, tipo: str = "debate", pautas: list[str] | None = None) -> dict:
    return {"termo": termo, "posicao": 1, "volume": "50K", "url": "https://x.com/search?q=x",
            "aparicoes_recentes": 2, "tipo": tipo, "pautas": pautas if pautas is not None else ["seguranca_justica"],
            "atores": []}


MANCHETES = [{"titulo": "Câmara aprova PEC da Segurança Pública em primeiro turno", "veiculo": "Folha", "url": "u1"}]
REDES = [
    {"rede": "Telegram", "canal": "Canal D", "campo": "direita", "titulo": "PEC da segurança é golpe contra estados",
     "url": "u2", "engajamento": 9000},
    {"rede": "Bluesky", "canal": "Conta E", "campo": "esquerda", "titulo": "A PEC da Segurança Pública avança",
     "url": "u3", "engajamento": 40},
]


class TestBusca(unittest.TestCase):
    def test_tokens(self) -> None:
        self.assertEqual(painel_x.tokens_termo("#PECdaSeguranca"), ["pec", "seguranca"])
        self.assertEqual(painel_x.tokens_termo("Moraes"), ["moraes"])
        self.assertEqual(painel_x.tokens_termo("PT"), ["pt"])

    def test_tokens_hashtags(self) -> None:
        self.assertEqual(painel_x.tokens_termo("#Escala6x1"), ["escala", "6x1"])
        self.assertEqual(painel_x.tokens_termo("#STFVergonha"), ["stf", "vergonha"])
        self.assertEqual(painel_x.tokens_termo("PTnaCamara"), ["pt", "camara"])

    def test_busca_parcial_pela_palavra_mais_longa(self) -> None:
        fontes = [{"rede": "Imprensa", "canal": "Folha", "campo": "veiculos", "texto": "Lula sanciona lei", "url": "",
                   "peso": 1}, {"rede": "Telegram", "canal": "C", "campo": "direita", "texto": "Fora já", "url": "",
                   "peso": 1}]
        ecos = painel_x._ecos("#ForaLula", fontes)
        self.assertEqual((ecos["busca"], ecos["mencoes"]), ("parcial:lula", 1))

    def test_menciona_palavra_inteira(self) -> None:
        self.assertTrue(painel_x.menciona(["pt"], "O PT reagiu à decisão"))
        self.assertFalse(painel_x.menciona(["pt"], "Captura de tela"))
        self.assertTrue(painel_x.menciona(["pec", "seguranca"], "PEC da Segurança"))


class TestPainel(unittest.TestCase):
    def _gerar(self, termos: list[dict], resposta_gemini: list | None = None) -> dict:
        env = {"GEMINI_API_KEY": "x"} if resposta_gemini is not None else {"GEMINI_API_KEY": ""}
        corpo = json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(resposta_gemini)}]}}]})
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = corpo.encode()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", env), \
                mock.patch.object(painel_x.urllib.request, "urlopen", return_value=resp):
            pacote = painel_x.gerar_painel_x(
                x_cl=termos, yt_cl=[], curtos_cl=[], redes_cl=REDES, google_cl=[], manchetes_cl=MANCHETES,
                pautas_nomes={"seguranca_justica": "Segurança"}, destino=Path(tmp))
            self.assertTrue((Path(tmp) / "x.json").exists())
        return pacote

    def test_ecos_por_campo_e_rede(self) -> None:
        t = self._gerar([_termo("#PECdaSeguranca")])["termos"][0]
        self.assertEqual(t["ecos"]["mencoes"], 3)
        self.assertEqual(t["ecos"]["por_campo"], {"veiculos": 1, "direita": 1, "esquerda": 1})
        self.assertEqual(t["ecos"]["fontes"][0]["rede"], "Imprensa")
        self.assertTrue(t["politico"])

    def test_sem_trecho_fica_sem_explicacao(self) -> None:
        pacote = self._gerar([_termo("Flamengo", tipo="fora", pautas=[])], resposta_gemini=[])
        t = pacote["termos"][0]
        self.assertEqual((t["contexto"], t["explicacao"]), ("sem_contexto", ""))
        self.assertFalse(t["politico"])

    def test_sem_gemini_nao_explica(self) -> None:
        t = self._gerar([_termo("#PECdaSeguranca")])["termos"][0]
        self.assertEqual((t["contexto"], t["explicacao"]), ("nao_explicado", ""))

    def test_gemini_explica_e_descarta_coincidencia(self) -> None:
        resposta = [{"id": 0, "explicacao": "Câmara aprovou a PEC da Segurança em 1º turno.", "trechos_conferem": True},
                    {"id": 1, "explicacao": "inventada", "trechos_conferem": False}]
        pacote = self._gerar([_termo("#PECdaSeguranca"), _termo("Câmara")], resposta)
        a, b = pacote["termos"]
        self.assertEqual(a["contexto"], "com_contexto")
        self.assertIn("PEC", a["explicacao"])
        self.assertEqual((b["contexto"], b["explicacao"], b["ecos"]["fontes"]), ("coincidencia", "", []))


if __name__ == "__main__":
    unittest.main()
