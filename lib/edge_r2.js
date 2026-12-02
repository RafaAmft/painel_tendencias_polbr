// Utilitário autoral para leitura de objetos JSON no Cloudflare R2 (Pages Functions).

export function obterBucket(env) {
  return env.ARQUIVO || env.PAINEL_R2 || null;
}

export function chaveR2(env, nomeArquivo) {
  const prefixo = String(env.R2_PREFIX || "polbr").replace(/^\/+|\/+$/g, "");
  return `${prefixo}/${nomeArquivo}`;
}

export async function responderJsonR2(env, nomeArquivo, maxAgeSegundos = 120) {
  const bucket = obterBucket(env);
  if (!bucket) {
    return Response.json(
      { erro: "Binding R2 (ARQUIVO) não configurado no Cloudflare Pages." },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
  const chave = chaveR2(env, nomeArquivo);
  const objeto = await bucket.get(chave);
  if (!objeto) {
    return Response.json(
      { erro: `Aguardando primeira rodada gravar ${chave} no R2.` },
      { status: 404, headers: { "Cache-Control": "no-store" } }
    );
  }
  return new Response(objeto.body, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": `public, max-age=${maxAgeSegundos}, stale-while-revalidate=60`,
    },
  });
}
