# Auditoria das fontes: estamos recebendo mesmo?

Até a rodada de 06/12/2026, os coletores transformavam qualquer falha em "0 itens" ou em dados reaproveitados:
perfil inexistente, erro de rede, conta parada há meses, token vencido e cota excedida tinham o mesmo resultado, e a
etapa aparecia como "OK" na saúde do ciclo. O painel não tinha como saber quantas das contas monitoradas entregavam
alguma coisa, nem de que campo eram.

As regras comuns ficam em `motor/diagnostico.py`.

## O que cada rodada grava agora

YouTube, Kwai, Bluesky e Telegram registram, para cada canal/perfil/conta, **por que** ele entregou ou não entregou
itens:

| Status | Significa |
|---|---|
| `ok` | Entregou itens |
| `ok_limite` | Entregou itens, mas tudo o que foi lido estava na janela: a conta publicou mais do que o coletor lê (YouTube: 10 vídeos; Bluesky: 15 posts; Telegram: a prévia pública) |
| `inativa` | Tem posts próprios, mas nenhum nas últimas 72 h (`ultimo_post_h` diz há quanto tempo) |
| `so_reposts` | Só reposts de terceiros, que o coletor descarta |
| `sem_texto` | Publicou na janela, mas só mídia sem texto, que o coletor descarta |
| `vazia` | A fonte respondeu sem nenhum post |
| `nao_encontrada` | Perfil inexistente (Bluesky, Kwai), canal sem prévia pública (Telegram) ou playlist inexistente (YouTube) |
| `cota_excedida` | A API do YouTube recusou por cota |
| `extracao_falhou` | A página do Kwai veio, mas sem o estado de onde o coletor tira os vídeos (`motivo_extracao`: `sem_estado_nuxt` costuma ser bloqueio ou captcha) |
| `erro` | Falha de rede, HTTP ou formato (o campo `erro` traz o motivo) |

No Kwai, cada perfil diz também de onde vieram os dados (`origem`: `rede`, `cache` ou `cache_apos_erro`) e a idade do
cache (`cache_idade_h`).

O TikTok é coletado por hashtag, não por conta, então o diagnóstico é da fonte inteira (`diagnostico_fonte`):
`origem` (`apify`, `cache_intervalo`, `cache_apos_erro`, `cache_sem_token`), idade dos dados, quantos vídeos
reaproveitados já passaram da janela de 72 h e quantos ficaram com o campo `veiculos` só porque o autor não está em
`perfis_campo`. **Atenção:** quando o Apify falha, o coletor reaproveita a última coleta e o consolidador não filtra por
data; `itens_fora_janela_agora` mostra quantos vídeos velhos estão entrando no painel por isso.

### Saúde de cada fonte

Cada coletor devolve `saude_fonte` (`ok`, `degradado` ou `falhou`, com o motivo). Uma etapa que terminou sem exceção,
mas com a fonte falhando por dentro (token vencido, cota, nenhuma conta respondendo), deixa a rodada `degradado` em
`/api/saude`, com a lista em `fontes_com_problema`. Antes, uma etapa quebrada ainda deixava a rodada como `ok`.

Onde ver:

- **`/api/saude`**: `status`, `fontes_com_problema`, `alertas_cobertura` (todas as fontes) e `cobertura_fontes`
  (`{fonte: {cobertura, diagnostico_contas}}`; para o TikTok, `{diagnostico_fonte}`). `cobertura_redes` e
  `diagnostico_contas_redes` continuam lá para o Bluesky e o Telegram.
- **`rodadas.jsonl`**: `fontes_com_problema`, `cobertura_redes` e `cobertura_fontes` com os números de cada rodada.
- **Log do GitHub Actions**: as linhas `[youtube]`, `[kwai]`, `[redes]`, `[tiktok]` e, no fim,
  `[rodar_ciclo] fonte com problema: ...`.

Ainda sem diagnóstico: Google Trends, X (trends24) e mercado (`coletor_sinais.py`, `coletor_mercado.py`).

Um campo recebe alerta quando tem menos de `MIN_CONTAS_ATIVAS_CAMPO` contas entregando itens (padrão 2; variável de
ambiente). Nesse caso, uma diferença entre campos naquela rede pode ser falta de fonte, não diferença de agenda.

`versao_coletor` (hoje 1) muda quando a regra de coleta passar a trazer outro volume, como a paginação. As médias por
canal e os bursts não devem comparar rodadas de versões diferentes sem ajuste.

## Auditoria profunda (sob demanda)

O diagnóstico da rodada só vê o que o coletor lê. Para saber quanto fica de fora, rode na raiz do repositório:

```bash
python3 ferramentas/auditoria_fontes.py
```

Ela lê até 100 posts por conta no Bluesky e grava o resultado conta a conta em `dados/auditoria/redes.json`
(fora do git). Não usa chave nem login.

## Contas pausadas

Uma conta parada há mais de 6 meses fica na config com `"ativo": false`, `pausada_em` e `motivo_pausa`. Os coletores
não a leem; ela aparece só na contagem `pausadas` da cobertura (por rede e por campo), e um campo que ficou só com contas
pausadas continua recebendo alerta. Para saber se alguma voltou a publicar:

```bash
python3 ferramentas/revisar_pausadas.py            # VOLTOU = post nos últimos 30 dias (--dias muda o limite)
```

O resultado vai para `dados/auditoria/pausadas.json`. Para reativar uma conta, apague as três chaves na config.

### Revisão de 07/12/2026

- **Pausadas (99):** Bluesky 47, Telegram 30, YouTube 14 e Kwai 8, todas sem posts há mais de 180 dias (a mais
  recente, 184 dias). Contas paradas entre 30 e 180 dias continuam ativas.
- **Removidas (5), por identidade:** Kwai `techcontraflavio` (hoje "Patakorí TV") e `fabioterueloficial` (hoje
  "jovem09", parado há 345 dias); Bluesky `presidencia.gov.br` (não existe); Telegram `ministeriopublicofederal`
  (249 inscritos, parado desde 2018, não parece oficial); YouTube `ocalheiros` (hoje "Anarcofino Inc.").
- **Bluesky sem direita nem centro:** depois da pausa, os dois campos ficam com 0 contas ativas. Uma busca pelos 107
  nomes de direita e centro das outras listas só achou perfis abandonados (cerca de 800 dias) ou homônimos; os únicos
  candidatos ativos são veículos (Gazeta do Povo e Congresso em Foco). O Bluesky mede a agenda da esquerda, da imprensa e
  das instituições, e não serve para comparar lados.

Contas ativas por campo depois da revisão:

| Campo | YouTube | Kwai | Bluesky | Telegram |
|---|---|---|---|---|
| Esquerda | 81 de 87 | 11 de 11 | 29 de 59 | 8 de 17 |
| Direita | 79 de 83 | 5 de 7 | 0 de 4 | 26 de 37 |
| Centro | 11 de 13 | 3 de 3 | 0 de 4 | 2 de 3 |

## Campos e comparação entre lados (desde 10/12/2026)

- **Campo `religioso`:** os 18 canais do YouTube com `nicho: religiao` e 3 canais do Telegram dos mesmos líderes
  (Bispo Macedo, Frei Gilson e Padre Paulo Ricardo) saíram de direita (7), instituição (3) e veículos (11). Antes, os
  devocionais contavam como imprensa. O `grupo` de cada conta continua com a inclinação política original. O campo tem
  enquadramento próprio nos Assuntos do Dia e teto menor no pool do Gemini (5 vídeos no consolidador, 6 itens no
  analytics), para não tirar espaço da imprensa.
- **Bluesky fora da comparação entre lados:** posts de esquerda, direita e centro do Bluesky não entram na matriz
  "Bluesky + Telegram", nas curvas de esquerda e direita dessa aba nem nos bursts dela; lá, os lados vêm só do Telegram.
  O Bluesky continua na linha do tempo, nos Assuntos do Dia e na curva de veículos (`REDES_SEM_COMPARACAO_LADOS` em
  `motor/comum.py`).
- **Quebra de série:** cada ponto de `serie_historica.jsonl` grava `versao_campos` (hoje 2). Bursts, curvas e a leitura
  de 48 h usam só pontos da versão atual; os anteriores ficam no arquivo. Depois da mudança, as curvas recomeçam e os
  bursts voltam após 6 rodadas (cerca de 18 h).

## Seleção dos Assuntos do Dia (quadro 1, desde 10/12/2026)

O Gemini agrupa os assuntos a partir de uma seleção de até 115 itens (`_selecionar_pool_assuntos` em
`motor/consolidador.py`). Correções:

- Bluesky e Telegram têm 10 vagas cada, ranqueadas dentro da própria rede. Antes disputavam 20 vagas num ranking único,
  em que as views do Telegram (milhares) venciam as curtidas do Bluesky (dezenas).
- No máximo 2 itens por conta em cada bloco (YouTube por campo, Kwai + TikTok, Bluesky, Telegram).
- As manchetes da imprensa entram antes dos termos do Google Trends e do X, que são os primeiros a sair no corte.

A composição da seleção sai no log (`[consolidador] pool dos assuntos: ...`) e em `quadro.json`
(`meta.composicao_pool_assuntos`).

## Retrato de referência (06/12/2026, domingo à noite)

| | Bluesky | Telegram |
|---|---|---|
| Contas monitoradas | 98 | 84 |
| Entregaram itens | 29 | 28 |
| Inativas nas 72 h | 67 (47 há mais de 6 meses) | 56 (31 há mais de 6 meses) |
| Cortadas pelo limite | 9 | 10 (prévia pública cheia) |
| Posts coletados / publicados com texto nas 72 h | 223 / 714 ou mais | 254 / 269 ou mais |

Por campo, contas que entregaram itens:

| Campo | Bluesky | Telegram |
|---|---|---|
| Esquerda | 19 de 59 | 5 de 17 |
| Direita | 0 de 4 | 11 de 37 |
| Centro | 0 de 4 | 1 de 3 |
| Veículos | 6 de 20 | 8 de 19 |
| Instituições | 4 de 11 | 3 de 8 |

Na rodada de 07/12/2026 às 00:18 UTC (antes do diagnóstico das outras fontes): YouTube com 179 de 269 canais
entregando vídeos (os outros 90 sem motivo registrado), Kwai com 91 vídeos sem nenhum perfil relido na rede (cache de
3,5 h da rodada anterior, normal) e TikTok com o Apify respondendo 401 (token inválido), etapa marcada como OK.

Problemas abertos, para os próximos PRs:

1. Paginação no Bluesky e no Telegram até o limite das 72 h (o coletor perde cerca de 70% dos posts do Bluesky).
2. ~~Revisão da lista de contas~~ (07/12/2026), ~~campo `religioso` e Bluesky fora da comparação entre lados~~
   (10/12/2026). Ainda comparam lados somando todas as redes, com o Bluesky dentro: atores (índice bayesiano) e pontos
   cegos por macro-pauta.
3. TikTok: renovar o `APIFY_TOKEN` e decidir se dados reaproveitados fora da janela devem continuar entrando no painel.
