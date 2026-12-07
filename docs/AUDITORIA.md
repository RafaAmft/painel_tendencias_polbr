# Auditoria das fontes: estamos recebendo mesmo?

Até a rodada de 06/12/2026, o coletor de redes (`motor/coletor_redes.py`) transformava qualquer falha em "0 itens":
perfil inexistente, erro de rede, conta parada há meses e conta que só reposta tinham o mesmo resultado. O painel não
tinha como saber quantas das contas monitoradas entregavam alguma coisa, nem de que campo eram.

## O que cada rodada grava agora

O coletor de redes registra, para cada conta, **por que** ela entregou ou não entregou itens:

| Status | Significa |
|---|---|
| `ok` | Entregou itens |
| `ok_limite` | Entregou itens, mas tudo o que foi lido estava na janela: a conta publicou mais do que o coletor lê (Bluesky: 15 posts; Telegram: a prévia pública) |
| `inativa` | Tem posts próprios, mas nenhum nas últimas 72 h (`ultimo_post_h` diz há quanto tempo) |
| `so_reposts` | Só reposts de terceiros, que o coletor descarta |
| `sem_texto` | Publicou na janela, mas só mídia sem texto, que o coletor descarta |
| `vazia` | A fonte respondeu sem nenhum post |
| `nao_encontrada` | Perfil inexistente (Bluesky) ou canal sem prévia pública (Telegram) |
| `erro` | Falha de rede, HTTP ou formato (o campo `erro` traz o motivo) |

Onde ver:

- **`/api/saude`**: `cobertura_redes` (resumo por rede, status e campo), `alertas_cobertura` e
  `diagnostico_contas_redes` (uma linha por conta).
- **`rodadas.jsonl`**: `cobertura_redes` com os números de cada rodada, para acompanhar a série.
- **Log do GitHub Actions**: as linhas `[redes] ...` e `[redes] alerta de cobertura: ...`.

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

Problemas abertos, para os próximos PRs:

1. Paginação no Bluesky e no Telegram até o limite das 72 h (o coletor perde cerca de 70% dos posts do Bluesky).
2. Revisão da lista de contas: as paradas há mais de 6 meses, `presidencia.gov.br` (perfil inexistente) e a falta de
   contas ativas de direita e centro no Bluesky.
