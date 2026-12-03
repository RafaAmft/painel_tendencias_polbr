# Pendências Abertas e Próximos Passos (Roadmap)

Registro consolidado das pendências operacionais e da evolução analítica planejada para o **Painel de Tendências · PolBR**.

---

## 1. Pendências Operacionais Abertas (Curto Prazo)

- [ ] **Ativar o gatilho automático de 3h (`GITHUB_PAT` no Cloudflare Worker):**
  - Gerar um *Fine-grained Personal Access Token* no GitHub com escopo exclusivo em `RafaAmft/painel_tendencias_polbr` e permissão `Actions: Read and write`.
  - Cadastrar como Secret **`GITHUB_PAT`** em `painel-tendencias-polbr` (Cloudflare → *Settings → Variables and Secrets*).
- [ ] **Revisar `APIFY_TOKEN` da coleta do TikTok:**
  - Na 1ª rodada em produção, a API da Apify respondeu `HTTP 401 Unauthorized` (falha isolada sem impactar as demais fontes).
  - Gerar/atualizar o token válido na conta da Apify e atualizar o Secret `APIFY_TOKEN` no GitHub Actions.

---

## 2. Próximas Evoluções de Produto (Priorizadas)

### Fase A — Enquadramento por Campo nos *Assuntos do Dia* (*Framing*)
- Aproveitar a chamada única já existente ao Gemini em `motor/consolidador.py` (custo adicional zero) para extrair, em cada *Assunto do Dia* multi-campo:
  - **Ângulo Esquerda / Base:** síntese de 1 frase de como os canais desse campo narram o episódio.
  - **Ângulo Direita / Oposição:** síntese de 1 frase do argumento central nesse campo.
  - **Ângulo Imprensa / Institucional:** foco factual predominante nos veículos e órgãos oficiais.
- Exibir lado a lado ao clicar no card do assunto na página inicial (`/`).

### Fase B — Memória Temporal: Delta de 24h / 7d e Contágio de Agenda
- Consumir os retratos históricos já gravados a cada 3h em `s3://radar-arquivo/polbr/arquivo/YYYY-MM-DD/HHMM.json`:
  - Mostrar variação percentual (`▲ +X,X pp vs 24h`) nas células da **Matriz Pauta × Campo** e no ranking de **Atores em Evidência**.
  - Criar visão `/historico/` com série temporal das 10 pautas (7d / 30d) e identificação de qual campo/rede puxou cada pauta primeiro.

### Fase C — Alertas Ativos de "Furo de Bolha" (Bot Privado no Telegram)
- Disparar resumo curto via Bot API do Telegram apenas em anomalias relevantes:
  - *Assunto do Dia* inédito presente simultaneamente em `>= 3` campos ideológicos;
  - Pico abrupto de tração (`views/hora` muito acima da linha de base do canal).

### Fase D — Saúde e Curadoria Viva do Universo Monitorado
- Sugestão automática de atores emergentes citados com frequência nos títulos/Trends que ainda não constam em `config/taxonomia.json`.
- Sinalização em `/api/saude` de canais inativos há mais de 30 dias.
