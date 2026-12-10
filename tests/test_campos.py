"""Campo religioso, Bluesky fora da comparação entre lados e versão da série histórica."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from motor import analytics
from motor.comum import CAMPOS_ORDEM, PASTA_CONFIG, VERSAO_CAMPOS, compara_lados
from motor.consolidador import _construir_matriz_bloco, _montar_enquadramentos_seguros

PAUTAS = {"economia_fiscal": "Economia", "trabalho": "Trabalho"}


def _item(rede: str, campo: str, pauta: str) -> dict:
    return {"rede": rede, "campo": campo, "tipo": "debate", "pautas": [pauta], "titulo": f"{rede} {campo}", "url": ""}


class TestCampoReligioso(unittest.TestCase):
    def test_religioso_e_campo_proprio(self) -> None:
        self.assertIn("religioso", CAMPOS_ORDEM)
        matriz = _construir_matriz_bloco([_item("YouTube", "religioso", "trabalho")], PAUTAS, False, "x")
        linha = next(r for r in matriz["linhas"] if r["id"] == "trabalho")
        self.assertEqual(linha["religioso"], 100.0)
        self.assertEqual(linha["veiculos"], 0.0)

    def test_enquadramento_religioso_so_com_itens_do_campo(self) -> None:
        from collections import Counter
        itens = [_item("YouTube", "religioso", "trabalho"), _item("YouTube", "veiculos", "trabalho")]
        enq = _montar_enquadramentos_seguros({"religioso": "leitura religiosa", "direita": "inventado"}, itens,
                                             Counter(it["campo"] for it in itens))
        self.assertEqual(enq["religioso"], "leitura religiosa")
        self.assertNotIn("direita", enq)
        self.assertIn("imprensa_institucional", enq)

    def test_contas_religiosas_da_config(self) -> None:
        canais = json.loads((PASTA_CONFIG / "fontes_youtube.json").read_text(encoding="utf-8"))
        religiosos = [c for c in canais if c.get("nicho") == "religiao"]
        self.assertTrue(religiosos)
        self.assertTrue(all(c["campo"] == "religioso" for c in religiosos))


class TestBlueskySemComparacaoDeLados(unittest.TestCase):
    def test_compara_lados(self) -> None:
        self.assertFalse(compara_lados({"rede": "Bluesky", "campo": "esquerda"}))
        self.assertTrue(compara_lados({"rede": "Bluesky", "campo": "veiculos"}))
        self.assertTrue(compara_lados({"rede": "Telegram", "campo": "esquerda"}))

    def test_gatilho_de_burst_ignora_esquerda_do_bluesky(self) -> None:
        bsky = {**_item("Bluesky", "esquerda", "trabalho"), "over_score": 9.0}
        tg = {**_item("Telegram", "esquerda", "trabalho"), "over_score": 2.0}
        gatilho = analytics._buscar_gatilho_burst([bsky, tg], "redes", "esquerda", "trabalho")
        self.assertEqual(gatilho["rede"], "Telegram")


class TestVersaoDaSerie(unittest.TestCase):
    def test_pontos_de_versao_antiga_ficam_fora_das_curvas(self) -> None:
        matriz = {"youtube": {"linhas": [{"id": "trabalho", **{c: 10.0 for c in CAMPOS_ORDEM}}]}}
        with tempfile.TemporaryDirectory() as tmp:
            antigos = [{"gerado_em": f"2026-12-0{i}T00:00:00Z", "pautas": {}} for i in range(1, 9)]
            (Path(tmp) / "serie_historica.jsonl").write_text("\n".join(json.dumps(h) for h in antigos) + "\n")
            bursts, series, _, n = analytics._atualizar_serie_e_detectar_bursts(
                "2026-12-10T00:00:00Z", matriz, {}, {"trabalho": "Trabalho"}, [], Path(tmp))
            gravados = (Path(tmp) / "serie_historica.jsonl").read_text().splitlines()
        self.assertEqual(n, 1)
        self.assertEqual(len(series["trabalho"]), 1)
        self.assertEqual(bursts, [])
        self.assertEqual(len(gravados), 9)  # o histórico antigo continua no arquivo
        self.assertEqual(json.loads(gravados[-1])["versao_campos"], VERSAO_CAMPOS)


if __name__ == "__main__":
    unittest.main()
