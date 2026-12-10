// Entrypoint unificado do Cloudflare Worker (painel-tendencias-polbr):
// 1) Serve /api/quadro, /api/analytics, /api/redes, /api/x, /api/mercado e /api/saude direto do R2 (prefixo polbr/)
// 2) Delega páginas estáticas (/, /analytics/, /redes/, /x/, /mercado/, /assets/*) ao diretório web/ (env.ASSETS)
// 3) Executa o gatilho agendado de 3 em 3 horas (5 */3 * * *) disparando coleta.yml no GitHub Actions

import { responderJsonR2 } from "./lib/edge_r2.js";

const ARQUIVOS_ROTA = {
  quadro: { arquivo: "quadro.json", ttl: 120 },
  analytics: { arquivo: "analytics.json", ttl: 120 },
  redes: { arquivo: "redes.json", ttl: 120 },
  mercado: { arquivo: "mercado.json", ttl: 120 },
  x: { arquivo: "x.json", ttl: 120 },
  saude: { arquivo: "saude.json", ttl: 60 },
};

const JANELA_MS = 60_000;
const MAX_REQ_POR_MINUTO = 60;
const contadorIp = new Map();

function checarLimiteIp(rota, ip) {
  const agora = Date.now();
  const chave = `${rota}:${ip}`;
  const reg = contadorIp.get(chave);
  if (!reg || agora - reg.inicio > JANELA_MS) {
    contadorIp.set(chave, { inicio: agora, total: 1 });
  } else {
    reg.total += 1;
    if (reg.total > MAX_REQ_POR_MINUTO) return false;
  }
  if (contadorIp.size > 10_000) {
    for (const [k, v] of contadorIp.entries()) {
      if (agora - v.inicio > JANELA_MS) contadorIp.delete(k);
    }
  }
  return true;
}

async function dispararColetaGithub(env) {
  const token = String(env.GITHUB_PAT || env.GITHUB_TOKEN || "").trim();
  if (!token) {
    console.log("Cron 3h: GITHUB_PAT ainda não configurado nas variáveis do Worker; ignorando disparo.");
    return { ok: false, motivo: "sem_github_pat" };
  }
  const repo = env.GITHUB_REPO || "RafaAmft/painel_tendencias_polbr";
  const workflow = env.GITHUB_WORKFLOW || "coleta.yml";
  const ref = env.GITHUB_REF || "main";
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`;

  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "painel-tendencias-polbr-worker/1.0",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref }),
  });

  if (!resp.ok) {
    const erroTxt = await resp.text();
    throw new Error(`GitHub Actions HTTP ${resp.status}: ${erroTxt.slice(0, 200)}`);
  }
  return { ok: true, repo, workflow, ref, disparado_em: new Date().toISOString() };
}

async function diagnosticarRelogio(env) {
  const token = String(env.GITHUB_PAT || env.GITHUB_TOKEN || "").trim();
  const repo = env.GITHUB_REPO || "RafaAmft/painel_tendencias_polbr";
  const workflow = env.GITHUB_WORKFLOW || "coleta.yml";

  const agora = new Date();
  const prox = new Date(agora);
  prox.setUTCMinutes(5, 0, 0);
  const resto = prox.getUTCHours() % 3;
  if (resto !== 0 || prox <= agora) {
    const avanco = resto === 0 ? 3 : 3 - resto;
    prox.setUTCHours(prox.getUTCHours() + avanco);
  }

  if (!token) {
    return {
      ok: false,
      pat_configurado: false,
      ritmo_cron: "5 */3 * * *",
      proximo_disparo_utc: prox.toISOString(),
      detalhe: "Segredo GITHUB_PAT não encontrado nas variáveis deste Worker.",
    };
  }

  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}`;
  const resp = await fetch(url, {
    method: "GET",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "painel-tendencias-polbr-worker/1.0",
    },
  });

  if (!resp.ok) {
    return {
      ok: false,
      pat_configurado: true,
      github_http: resp.status,
      ritmo_cron: "5 */3 * * *",
      proximo_disparo_utc: prox.toISOString(),
      detalhe: `Token presente, mas GitHub API respondeu HTTP ${resp.status} ao consultar ${workflow}.`,
    };
  }

  const dados = await resp.json();
  return {
    ok: dados.state === "active",
    pat_configurado: true,
    github_http: 200,
    workflow_nome: dados.name,
    workflow_estado: dados.state,
    ritmo_cron: "5 */3 * * *",
    proximo_disparo_utc: prox.toISOString(),
  };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname.startsWith("/api/")) {
      const rota = url.pathname.replace(/^\/api\/+|\/+$/g, "");
      if (rota !== "relogio" && !ARQUIVOS_ROTA[rota]) {
        return Response.json({ erro: "Rota de API não encontrada." }, { status: 404 });
      }
      if (request.method !== "GET" && request.method !== "HEAD") {
        return Response.json({ erro: "Método não permitido." }, { status: 405 });
      }

      const chaveExigida = String(env.PAINEL_API_KEY || "").trim();
      if (chaveExigida) {
        const informada =
          request.headers.get("X-Painel-Key") || url.searchParams.get("chave") || "";
        if (informada !== chaveExigida) {
          return Response.json({ erro: "Acesso não autorizado." }, { status: 401 });
        }
      }

      const ip = request.headers.get("CF-Connecting-IP") || "local";
      if (!checarLimiteIp(rota, ip)) {
        return Response.json(
          { erro: "Limite de requisições por minuto excedido." },
          { status: 429, headers: { "Retry-After": "60" } }
        );
      }

      if (rota === "relogio") {
        const diag = await diagnosticarRelogio(env);
        return Response.json(diag, {
          status: diag.ok ? 200 : 503,
          headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
        });
      }

      const spec = ARQUIVOS_ROTA[rota];
      const resp = await responderJsonR2(env, spec.arquivo, spec.ttl);
      const headers = new Headers(resp.headers);
      headers.set("X-Content-Type-Options", "nosniff");
      return new Response(resp.body, { status: resp.status, headers });
    }

    if (env.ASSETS) {
      return env.ASSETS.fetch(request);
    }
    return new Response("Serviço ativo.", { status: 200 });
  },

  async scheduled(_event, env, ctx) {
    ctx.waitUntil(
      dispararColetaGithub(env).then(
        (res) => console.log("Cron 3h resultado:", JSON.stringify(res)),
        (err) => console.error("Cron 3h erro:", err.message)
      )
    );
  },
};
