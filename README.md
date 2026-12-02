# Painel de Tendências · PolBR

Observatório proprietário e contínuo da agenda pública digital, redes sociais e mercado no Brasil, operando em ciclos de **3 horas**.

## Arquitetura

```text
painel_tendencias_polbr/
├── config/                  # Taxonomia (10 pautas + atores) e listas estruturadas de canais/fontes
├── motor/                   # Pipeline Python 3.12 autoral (sem dependências obrigatórias)
│   ├── classificador.py     # Classificador híbrido v2 (Gemini 3.5 Flash-Lite em lote + cache SHA-1 + regras locais)
│   ├── coletor_youtube.py   # YouTube Data API v3 (269 canais · janela 72h · views/hora)
│   ├── coletor_kwai.py      # Kwai público (42 perfis · cache por perfil 3,5h · extração segura Nuxt)
│   ├── coletor_tiktok.py    # TikTok via API REST Apify (Bearer token + intervalo configurável)
│   ├── coletor_redes.py     # Bluesky (ATProto API pública) + Telegram (canais públicos web)
│   ├── coletor_sinais.py    # Google Trends BR (RSS + trendspyg) + X Brasil (trends24)
│   ├── coletor_mercado.py   # Indicadores (Yahoo Finance + BCB SGS/PTAX) + Manchetes RSS da imprensa
│   ├── consolidador.py      # Pool ampliado (~115 itens) -> Assuntos do Dia, Matriz Pauta×Campo, Redes e Mercado
│   └── rodar_ciclo.py       # Orquestrador tolerante a falhas parciais + saúde operacional
├── web/                     # Interface estática (Cloudflare Pages: `/`, `/redes/`, `/mercado/`)
├── functions/api/           # Cloudflare Pages Functions (`/api/quadro`, `/api/redes`, `/api/mercado`, `/api/saude`)
└── workers/gatilho-cron/    # Cloudflare Worker dedicado (`5 */3 * * *`) disparando `coleta.yml`
```

## Configuração no GitHub (`Settings → Secrets and variables → Actions`)

### Secrets
- `GEMINI_API_KEY`: chave da Google AI Studio (classificador híbrido + agrupamento de Assuntos do Dia)
- `YOUTUBE_API_KEY`: chave da YouTube Data API v3
- `APIFY_TOKEN`: token da Apify (coleta do TikTok; opcional)
- `R2_ACCESS_KEY_ID` e `R2_SECRET_ACCESS_KEY`: credenciais S3 do bucket Cloudflare R2

### Variables
- `R2_ACCOUNT_ID`: ID da conta Cloudflare
- `R2_BUCKET`: nome do bucket R2 (pode usar o mesmo bucket existente — os arquivos ficam isolados no prefixo `polbr/`)
- `R2_PREFIX` *(opcional)*: padrão `polbr`
- `GEMINI_MODEL` *(opcional)*: padrão `gemini-3.5-flash-lite`
- `TIKTOK_INTERVALO_H` *(opcional)*: padrão `168` (semanal; ajuste para `24` se quiser diário)

## Configuração no Cloudflare Pages

1. Conecte o repositório privado `RafaAmft/painel_tendencias_polbr`.
2. **Build output directory:** `web` (sem comando de build).
3. Em **Settings → Functions → R2 bucket bindings**, adicione o binding **`ARQUIVO`** apontando para o seu bucket R2.
4. *(Opcional)* Para exigir senha/token na API e nas páginas, defina a variável `PAINEL_API_KEY` no Pages e acesse com `?chave=SEU_TOKEN`.

## Execução local e testes

```bash
# Rodar testes automatizados
python3 -m unittest discover -s tests -v

# Executar um ciclo local completo (funciona mesmo sem chaves pagas usando fontes abertas + fallback local)
python3 -m motor.rodar_ciclo --pular-kwai
```

## Direitos Autorais

Consulte [`COPYRIGHT.md`](./COPYRIGHT.md) — Todos os direitos reservados a Rafael Amft.
