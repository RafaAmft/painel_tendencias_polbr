// Middleware autoral para /api/*: restringe métodos a GET, limita taxa por IP em memória e suporta token opcional.

const ROTAS_VALIDAS = new Set(["quadro", "redes", "mercado", "saude"]);
const MAX_REQ_POR_MINUTO = 45;
const JANELA_MS = 60_000;
const contadorIp = new Map();

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const segmentos = url.pathname.replace(/^\/+|\/+$/g, "").split("/");
  const rota = segmentos[1] || "";

  if (segmentos[0] !== "api" || !ROTAS_VALIDAS.has(rota)) {
    return Response.json({ erro: "Rota não encontrada." }, { status: 404 });
  }

  if (request.method !== "GET" && request.method !== "HEAD") {
    return Response.json({ erro: "Método não permitido." }, { status: 405 });
  }

  // Se o proprietário definir PAINEL_API_KEY no Pages, exige chave via header X-Painel-Key ou query ?chave=
  const chaveExigida = String(env.PAINEL_API_KEY || "").trim();
  if (chaveExigida) {
    const informada =
      request.headers.get("X-Painel-Key") || url.searchParams.get("chave") || "";
    if (informada !== chaveExigida) {
      return Response.json({ erro: "Acesso não autorizado." }, { status: 401 });
    }
  }

  const ip = request.headers.get("CF-Connecting-IP") || "local";
  const agora = Date.now();
  const chave = `${rota}:${ip}`;
  const registro = contadorIp.get(chave);

  if (!registro || agora - registro.inicio > JANELA_MS) {
    contadorIp.set(chave, { inicio: agora, total: 1 });
  } else {
    registro.total += 1;
    if (registro.total > MAX_REQ_POR_MINUTO) {
      return Response.json(
        { erro: "Limite de requisições por minuto excedido." },
        { status: 429, headers: { "Retry-After": "60" } }
      );
    }
  }

  if (contadorIp.size > 10_000) {
    for (const [k, val] of contadorIp.entries()) {
      if (agora - val.inicio > JANELA_MS) contadorIp.delete(k);
    }
  }

  const resposta = await context.next();
  const headers = new Headers(resposta.headers);
  headers.set("X-Content-Type-Options", "nosniff");
  return new Response(resposta.body, {
    status: resposta.status,
    statusText: resposta.statusText,
    headers,
  });
}
