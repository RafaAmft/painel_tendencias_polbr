# Pendências Abertas e Próximos Passos (Roadmap)

Registro consolidado das pendências operacionais e da evolução analítica planejada para o **Painel de Tendências · PolBR**.

---

## 1. Pendências Operacionais Abertas (Curto Prazo)

- [x] **Ativar o gatilho automático de 3h (`GITHUB_PAT` no Cloudflare Worker):** validado em produção via `/api/relogio` (`ok: true`, `github_http: 200`, ritmo `5 */3 * * *`).
- [ ] **Revisar `APIFY_TOKEN` da coleta do TikTok:**
  - Na 1ª rodada em produção, a API da Apify respondeu `HTTP 401 Unauthorized` (falha isolada sem impactar as demais fontes).
  - Gerar/atualizar o token válido na conta da Apify e atualizar o Secret `APIFY_TOKEN` no GitHub Actions.

---

## 2. Próximas Evoluções de Produto (Priorizadas)

### Fase A — Enquadramento por Campo nos *Assuntos do Dia* (*Framing*) ✅ Concluída
- Implantado em `motor/consolidador.py` e `web/index.html` aproveitando a mesma chamada única do Gemini (custo adicional zero) com trava anti-alucinação (só exibe enquadramento dos campos realmente presentes nos itens do assunto) e filtro clicável de fontes verificáveis:
  - **Enquadramento Esquerda:** síntese de 1 frase de como os canais desse campo narram o episódio.
  - **Enquadramento Direita:** síntese de 1 frase do argumento central nesse campo.
  - **Enquadramento Centro / Imprensa & Institucional:** posicionamento e foco factual nos veículos e órgãos oficiais.

### Fase B — Painel Acadêmico Paralelo & Memória Temporal (`/analytics/`) ✅ Em operação paralela
- Implantado em `motor/analytics.py` e `web/analytics/index.html` (`/analytics/` + `/api/analytics`), rodando lado a lado com o Quadro Geral (`/`) na mesma coleta de 3h e pré-semeado com 33 rodadas reais (`dados/semente/`):
  - **Filtro Acadêmico Calibrado nos Assuntos do Dia:** paridade `20 Esquerda × 20 Direita` com piso mínimo de tração (`≥ 0,75×`), teto anti-monopólio (`máx. 1 item por conta`) e *Overperforming Score* por canal com suavização Empirical Bayes ($m_0 = 3$).
  - **Sinais de Inteligência & Dinâmica de Agenda:** Termômetro de Foco/Entropia de Shannon por campo (CAP), detecção de explosões temporais (*Bursts* via Z-Score em janela móvel de 42h), *Pontos Cegos* (*Blindspots* `Esq × Dir`), gráfico interativo de evolução temporal (*Lead-Lag*), ranking *Overperforming* e Atores com suavização Empirical Bayes ($\alpha = 25$).
- **Próximo passo da Fase B:** após período de observação comparativa entre `/` e `/analytics/`, avaliar unificação do filtro calibrado no Quadro Geral principal e adição de deltas de 7d/30d nas células da Matriz Pauta × Campo.

### Fase C — Alertas Ativos de "Furo de Bolha" (Bot Privado no Telegram)
- Disparar resumo curto via Bot API do Telegram apenas em anomalias relevantes:
  - *Assunto do Dia* inédito presente simultaneamente em `>= 3` campos ideológicos;
  - Pico abrupto de tração (`views/hora` muito acima da linha de base do canal).

### Fase D — Saúde e Curadoria Viva do Universo Monitorado
- Sugestão automática de atores emergentes citados com frequência nos títulos/Trends que ainda não constam em `config/taxonomia.json`.
- Sinalização em `/api/saude` de canais inativos há mais de 30 dias.
