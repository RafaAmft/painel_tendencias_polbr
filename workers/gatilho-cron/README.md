# Gatilho Cron (Cloudflare Worker — 3 em 3 horas)

Este Worker dispara o workflow `coleta.yml` na branch `main` de `RafaAmft/painel_tendencias_polbr` pontualmente a cada 3 horas (`5 */3 * * *`).

## Publicação rápida

1. Crie um Fine-grained Personal Access Token no GitHub com acesso **apenas** ao repositório `painel_tendencias_polbr` e permissão **Actions: Read and write**.
2. Na pasta `workers/gatilho-cron`:

```bash
npx wrangler secret put GITHUB_PAT
npx wrangler deploy
```

Opcionalmente, defina `TRIGGER_SECRET` (`npx wrangler secret put TRIGGER_SECRET`) caso deseje acionar manualmente via `POST /disparar` com o header `X-Trigger-Secret`.
