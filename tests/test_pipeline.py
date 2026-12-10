"""Testes unitários e de integração do pipeline autoral Painel de Tendências PolBR."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from motor import comum, consolidador
from motor.classificador import ClassificadorAgenda, chave_item


class TestClassificadorEConsolidador(unittest.TestCase):
    def test_taxonomia_10_pautas_e_atores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clf = ClassificadorAgenda(arq_cache=Path(tmp) / "cache.json", api_key="")
            self.assertEqual(len(clf.pautas_nomes), 10)

            r_deb = clf.classificar("Câmara debate fim da escala 6x1 e impacto na CLT com Erika Hilton")
            self.assertEqual(r_deb["tipo"], "debate")
            self.assertIn("trabalho", r_deb["pautas"])
            self.assertIn("Erika Hilton", [a["nome"] for a in r_deb["atores"]])

            r_srv = clf.classificar("cotação dólar hoje comercial")
            self.assertEqual(r_srv["tipo"], "servico")

            r_fora = clf.classificar("Melhores momentos e gols da rodada do Brasileirão")
            self.assertEqual(r_fora["tipo"], "fora")
            self.assertEqual(r_fora["pautas"], [])

    def test_cache_llm_prioriza_gemini_sobre_regras(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            arq_cache = Path(tmp) / "cache.json"
            txt = "Entrevista exclusiva sobre pacote econômico"
            k = chave_item(txt)
            arq_cache.write_text(
                json.dumps({
                    "versao": 3,
                    "modelo": "gemini-3.5-flash-lite",
                    "itens": {k: {"tipo": "debate", "pautas": ["economia_fiscal", "politica_institucional"], "em": "2026-12-01", "v": 3}},
                    "uso_diario": {},
                }),
                encoding="utf-8",
            )
            clf = ClassificadorAgenda(arq_cache=arq_cache, api_key="")
            res = clf.classificar(txt)
            self.assertEqual(res["fonte"], "llm")
            self.assertEqual(res["pautas"], ["economia_fiscal", "politica_institucional"])

    def test_consolidador_gera_contratos_json_completos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            coleta = base / "coleta"
            saida = base / "saida"
            coleta.mkdir(parents=True)
            saida.mkdir(parents=True)

            (coleta / "youtube.json").write_text(json.dumps({
                "itens": [
                    {
                        "rede": "YouTube",
                        "id": "yt1",
                        "titulo": "Lula e Haddad discutem meta fiscal e juros da Selic",
                        "resumo": "",
                        "url": "https://youtube.com/watch?v=yt1",
                        "publicado_em": "2026-12-01T18:00:00Z",
                        "vph": 4200,
                        "views": 12000,
                        "likes": 900,
                        "canal": "Canal Esquerda",
                        "conta": "canalesq",
                        "campo": "esquerda",
                    },
                    {
                        "rede": "YouTube",
                        "id": "yt2",
                        "titulo": "Tarcísio e Bolsonaro criticam aumento de imposto e Selic alta",
                        "resumo": "",
                        "url": "https://youtube.com/watch?v=yt2",
                        "publicado_em": "2026-12-01T19:00:00Z",
                        "vph": 5100,
                        "views": 15000,
                        "likes": 1300,
                        "canal": "Canal Direita",
                        "conta": "canaldir",
                        "campo": "direita",
                    },
                ]
            }), encoding="utf-8")

            (coleta / "kwai.json").write_text(json.dumps({
                "itens": [
                    {
                        "rede": "Kwai",
                        "id": "kw1",
                        "titulo": "Debate sobre escala 6x1 avança no Congresso Nacional com Nikolas Ferreira",
                        "resumo": "",
                        "url": "https://www.kwai.com/@perfil/video/kw1",
                        "publicado_em": "2026-12-01T20:00:00Z",
                        "vph": 1900,
                        "views": 6000,
                        "likes": 400,
                        "canal": "Perfil Kwai",
                        "conta": "perfil",
                        "campo": "direita",
                    }
                ]
            }), encoding="utf-8")

            (coleta / "tiktok.json").write_text(json.dumps({"itens": []}), encoding="utf-8")
            (coleta / "redes.json").write_text(json.dumps({
                "itens": [
                    {
                        "rede": "Bluesky",
                        "id": "bs1",
                        "titulo": "Erika Hilton comenta PEC pelo fim da escala 6x1 na Câmara",
                        "resumo": "",
                        "url": "https://bsky.app/profile/erika/post/1",
                        "publicado_em": "2026-12-01T20:30:00Z",
                        "vph": 300,
                        "views": 0,
                        "likes": 850,
                        "engajamento": 1100,
                        "canal": "Erika Hilton",
                        "conta": "erikahilton.bsky.social",
                        "campo": "esquerda",
                    }
                ]
            }), encoding="utf-8")
            (coleta / "sinais.json").write_text(json.dumps({
                "google_trends": [{"termo": "selic copom", "volume": "50K+", "contexto": ["Haddad comenta decisão sobre juros"], "manchete": "Haddad comenta decisão sobre juros", "veiculo": "g1", "url": "https://g1.globo.com"}],
                "x_trends": [{"termo": "#Escala6x1", "volume": "42K", "posts_num": 42000, "url": "https://x.com/search?q=Escala6x1"}],
            }), encoding="utf-8")
            (coleta / "mercado.json").write_text(json.dumps({
                "temas_disponiveis": [{"id": "juros_inflacao", "nome": "Juros & Inflação"}],
                "indicadores": [{"id": "selic", "nome": "Meta Selic", "valor": 13.75, "variacao": 0.0, "tipo_variacao": "pp", "serie": [13.75, 13.75]}],
                "manchetes": [{"titulo": "Banco Central mantém atenção à meta fiscal e Selic", "resumo": "", "url": "https://agenciabrasil.ebc.com.br/1", "veiculo": "Agência Brasil", "publicado_em": "2026-12-01T20:00:00Z", "temas": ["juros_inflacao"]}],
                "fontes_status": [{"fonte": "Agência Brasil", "ok": True, "itens": 1}],
            }), encoding="utf-8")

            with (
                mock.patch.object(consolidador, "PASTA_COLETA", coleta),
                mock.patch.object(consolidador, "PASTA_SAIDA", saida),
                mock.patch.object(consolidador, "PASTA_DADOS", base),
                mock.patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False),
            ):
                quadro = consolidador.consolidar(etapas_execucao=[{"etapa": "teste", "ok": True}])

            self.assertTrue((saida / "quadro.json").exists())
            self.assertTrue((saida / "analytics.json").exists())
            self.assertTrue((saida / "baselines_canais.json").exists())
            self.assertTrue((saida / "serie_historica.jsonl").exists())
            self.assertTrue((saida / "redes.json").exists())
            self.assertTrue((saida / "x.json").exists())
            self.assertTrue((saida / "mercado.json").exists())
            self.assertGreaterEqual(len(quadro["assuntos"]), 1)
            primeiro = quadro["assuntos"][0]
            self.assertIn("enquadramentos", primeiro)
            self.assertIn("esquerda", primeiro["enquadramentos"])
            self.assertIn("direita", primeiro["enquadramentos"])
            self.assertNotIn("centro", primeiro["enquadramentos"])
            self.assertEqual(len(quadro["matriz"]["youtube"]["linhas"]), 10)
            self.assertGreaterEqual(len(quadro["pulso"]), 2)

            an = json.loads((saida / "analytics.json").read_text(encoding="utf-8"))
            self.assertEqual(an["meta"]["auditoria_pool"]["max_por_conta"], 1)
            self.assertGreaterEqual(len(an["overperforming"]), 1)
            self.assertEqual(len(an["foco_campos"]), 6)
            self.assertIn("economia_fiscal", an["series_pautas"])
            self.assertIn("economia_fiscal", an["lead_lag"])

    def test_analytics_v2_1_grade_bluesky_2_estagios_e_blindspots(self) -> None:
        from motor import analytics

        # 1. Filtro de programas genéricos vs cortes/lives temáticas
        self.assertTrue(analytics.eh_titulo_programa_generico("FAST NEWS - 2° EDIÇÃO - 06/12/26"))
        self.assertTrue(analytics.eh_titulo_programa_generico("Assista à íntegra do Jornal da Record | 05/12/2026"))
        self.assertTrue(analytics.eh_titulo_programa_generico("FAROESTE À BRASILEIRA, MELHORES MOMENTOS | DOMINGO 06/12/26"))
        self.assertTrue(analytics.eh_titulo_programa_generico("LIVE youtube.com/live/fbeW0lM"))
        self.assertTrue(analytics.eh_titulo_programa_generico("LULA AO VIVO"))
        self.assertFalse(analytics.eh_titulo_programa_generico("Gilmar propõe a Fachin regra que pode tirar caso Master da Segunda Turma | BOLETIM CNN"))
        self.assertFalse(analytics.eh_titulo_programa_generico("Presidente Lula e Janones falam com o Exército"))
        self.assertFalse(analytics.eh_titulo_programa_generico("Senado aprova projeto que proíbe ultraprocessados em escolas | Jornal da Band"))

        # 2. Contextualização de sinal aberto via Bluesky/Imprensa
        ctx, pautas_b, atores_b = analytics._contextualizar_termo_com_bluesky_imprensa(
            "#Escala6x1",
            midias_enriq=[{
                "rede": "Bluesky", "tipo": "debate", "campo": "veiculos", "canal": "Folha",
                "titulo": "Câmara acelera debate sobre PEC do fim da escala 6x1",
                "over_score": 2.4, "eh_programa_grade": False,
                "pautas": ["trabalho"], "atores": ["Erika Hilton"],
            }],
            manchetes_cl=[],
        )
        self.assertIn("Folha", ctx)
        self.assertEqual(pautas_b, ["trabalho"])
        self.assertEqual(atores_b, ["Erika Hilton"])

        # 3. Agrupamento em 2 estágios (Ancorar -> Vincular) + Blindspot de episódio concreto
        pool_mock = [
            {"campo": "veiculos", "rede": "Imprensa", "canal": "G1", "conta": "g1", "titulo": "Cúpula do Mercosul registra embate entre Lula e Milei", "url": "https://g1", "metrica": "G1", "over_score": 1.0, "baseline_canal": 0.0, "pautas": ["externa"], "atores": ["Lula", "Javier Milei"]},
            {"campo": "veiculos", "rede": "Bluesky", "canal": "Poder360", "conta": "poder360", "titulo": "Milei reage a discurso de Lula no Mercosul", "url": "https://bsky/1", "metrica": "80 ♥", "over_score": 2.5, "baseline_canal": 25.0, "pautas": ["externa"], "atores": ["Lula", "Javier Milei"]},
            {"campo": "direita", "rede": "YouTube", "canal": "Canal D1", "conta": "d1", "titulo": "MILEI ENQUADRA LULA AO VIVO NA CÚPULA!", "url": "https://yt/1", "metrica": "4.000/h", "over_score": 3.2, "baseline_canal": 900.0, "pautas": ["externa"], "atores": ["Lula", "Javier Milei"]},
            {"campo": "direita", "rede": "Telegram", "canal": "Canal D2", "conta": "d2", "titulo": "Recado duro da Argentina no bloco sul-americano", "url": "https://t.me/2", "metrica": "9.000 views", "over_score": 1.9, "baseline_canal": 4000.0, "pautas": ["externa"], "atores": ["Javier Milei"]},
            {"campo": "esquerda", "rede": "Bluesky", "canal": "Canal E1", "conta": "e1", "titulo": "Debate sobre fim da escala 6x1 avança", "url": "https://bsky/2", "metrica": "120 ♥", "over_score": 2.8, "baseline_canal": 30.0, "pautas": ["trabalho"], "atores": ["Erika Hilton"]},
            {"campo": "esquerda", "rede": "YouTube", "canal": "Canal E2", "conta": "e2", "titulo": "Trabalhadores pressionam Câmara pela PEC 6x1", "url": "https://yt/2", "metrica": "2.100/h", "over_score": 2.1, "baseline_canal": 800.0, "pautas": ["trabalho"], "atores": ["Erika Hilton"]},
        ]
        respostas_llm = [
            # Estágio 1: descobre episódio Mercosul apenas com itens 0 e 2, deixando 1 e 3 órfãos
            [{"assunto": "Confronto entre Lula e Milei no Mercosul", "resumo": "Tensão diplomática na cúpula.", "pauta": "externa", "termos_chave": ["mercosul", "milei", "cupula"], "ids": [0, 2], "enquadramentos": {"direita": "Exalta resposta de Milei.", "imprensa_institucional": "Registra tensão diplomática."}}],
            # Estágio 2: vincula órfãos 1 e 3 ao assunto idx=0
            {"vinculos": [{"id": 1, "idx": 0}, {"id": 3, "idx": 0}], "enquadramentos_extras": {}},
        ]
        with (
            mock.patch.dict("os.environ", {"GEMINI_API_KEY": "chave-teste"}, clear=False),
            mock.patch.object(analytics, "_chamar_gemini_json", side_effect=respostas_llm),
        ):
            assuntos_v2 = analytics._gerar_assuntos_calibrados(pool_mock, {"externa": "Exterior e geopolítica", "trabalho": "Trabalho e renda"})

        self.assertEqual(len(assuntos_v2), 1)
        self.assertEqual(assuntos_v2[0]["total_itens"], 4)  # subiu de 2 para 4 graças ao Estágio 2!

        blindspots = analytics._detectar_blindspots(
            assuntos_calibrados=assuntos_v2,
            todos_debate=[],
            pautas_nomes={"externa": "Exterior e geopolítica", "trabalho": "Trabalho e renda"},
        )
        self.assertEqual(len(blindspots), 1)
        self.assertEqual(blindspots[0]["tipo_blindspot"], "episodio")
        self.assertEqual(blindspots[0]["ponto_cego_de"], "esquerda")
        self.assertEqual(blindspots[0]["direita_vozes"], 2)
        self.assertEqual(blindspots[0]["esquerda_vozes"], 0)


if __name__ == "__main__":
    unittest.main()

