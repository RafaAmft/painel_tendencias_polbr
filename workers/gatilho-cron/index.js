// Cloudflare Worker dedicado: aciona workflow_dispatch no GitHub Actions a cada 3 horas.

async function dispararColeta(env) {
  const token = String(env.GITHUB_PAT || "").trim();
  if (!token) {
    throw new Error("Segredo GITHUB_PAT não configurado neste Worker.");
  }

  const repo = env.GITHUB_REPO || "RafaAmft/painel_tendencias_polbr";
  const workflow = env.GITHUB_WORKFLOW || "coleta.yml";
  const ref = env.GITHUB_REF || "main";
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`;

  const resposta = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "polbr-gatilho-cron/1.0",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref }),
  });

  if (!resposta.ok) {
    const detalhe = await resposta.text();
    throw new Error(`GitHub API HTTP ${resposta.status}: ${detalhe.slice(0, 220)}`);
  }

  return { ok: true, repo, workflow, ref, disparado_em: new Date().toISOString() };
}

export default {
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(
      dispararColeta(env).then(
        (r) => console.log("Coleta disparada:", JSON.stringify(r)),
        (err) => console.error("Falha ao disparar coleta:", err.message)
      )
    );
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/status") {
      return Response.json({
        servico: "polbr-gatilho-cron",
        alvo: env.GITHUB_REPO,
        workflow: env.GITHUB_WORKFLOW,
        ritmo: "5 */3 * * *",
      });
    }
    if (request.method === "POST" && url.pathname === "/disparar") {
      const chave = String(env.TRIGGER_SECRET || "").trim();
      if (!chave || request.headers.get("X-Trigger-Secret") !== chave) {
        return Response.json({ erro: "Não autorizado." }, { status: 401 });
      }
      const res = await dispararColeta(env);
      return Response.json(res);
    }
    return new Response("polbr-gatilho-cron ativo", { status: 200 });
  },
};
