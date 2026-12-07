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
2. Revisão da lista de contas: as paradas há mais de 6 meses, `presidencia.gov.br` (perfil inexistente) e a falta de
   contas ativas de direita e centro no Bluesky.
3. TikTok: renovar o `APIFY_TOKEN` e decidir se dados reaproveitados fora da janela devem continuar entrando no painel.
