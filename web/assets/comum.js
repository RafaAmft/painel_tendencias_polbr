// Utilitários compartilhados de UI, formatação e navegação entre páginas do Painel PolBR.

export const CAMPOS = [
  { id: "esquerda", nome: "Esquerda", cor: "var(--c-esquerda)" },
  { id: "direita", nome: "Direita", cor: "var(--c-direita)" },
  { id: "centro", nome: "Centro", cor: "var(--c-centro)" },
  { id: "religioso", nome: "Religiosos", cor: "var(--c-religioso)" },
  { id: "instituicao", nome: "Instituições", cor: "var(--c-instituicao)" },
  { id: "veiculos", nome: "Veículos", cor: "var(--c-veiculos)" },
];

export const MAPA_CAMPO_NOME = Object.fromEntries(CAMPOS.map((c) => [c.id, c.nome]));
export const MAPA_CAMPO_COR = Object.fromEntries(CAMPOS.map((c) => [c.id, c.cor]));

export function esc(valor) {
  return String(valor ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

export function formatarDataRelativa(iso) {
  if (!iso) return "—";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  const diffMin = Math.max(0, Math.round((Date.now() - dt.getTime()) / 60000));
  const horaBr = dt.toLocaleString("pt-BR", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
  if (diffMin < 2) return `agora (${horaBr})`;
  if (diffMin < 60) return `há ${diffMin} min (${horaBr})`;
  const h = Math.floor(diffMin / 60);
  return `há ${h}h (${horaBr})`;
}

export function urlComChave(caminho) {
  const paramsAtuais = new URLSearchParams(window.location.search);
  const chave = paramsAtuais.get("chave");
  if (!chave) return caminho;
  const sep = caminho.includes("?") ? "&" : "?";
  return `${caminho}${sep}chave=${encodeURIComponent(chave)}`;
}

export async function buscarDadosApi(rotaPadrao) {
  const params = new URLSearchParams(window.location.search);
  const fonteCustom = params.get("dados");
  const alvo = fonteCustom || urlComChave(rotaPadrao);
  const resp = await fetch(alvo, { cache: "no-store" });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const j = await resp.json();
      if (j && j.erro) msg = j.erro;
    } catch {
      // mantém status HTTP
    }
    throw new Error(msg);
  }
  return resp.json();
}

export function montarCabecalhoGlobal(paginaAtiva) {
  const el = document.getElementById("topo-global");
  if (!el) return;
  const abas = [
    { id: "quadro", rotulo: "Quadro Geral", href: "/" },
    { id: "analytics", rotulo: "Analytics", href: "/analytics/" },
    { id: "redes", rotulo: "Redes (72h)", href: "/redes/" },
    { id: "x", rotulo: "Em alta no X", href: "/x/" },
    { id: "mercado", rotulo: "Mercado & Imprensa", href: "/mercado/" },
  ];
  el.innerHTML = `
    <div class="topo-interno">
      <div class="marca-bloco">
        <span class="marca-selo"></span>
        <div>
          <div class="marca-titulo">Painel Tendências · PolBR</div>
          <div class="marca-sub" id="subtitulo-rodada">Observatório de agenda pública digital</div>
        </div>
      </div>
      <nav class="nav-abas" aria-label="Seções principais">
        ${abas
          .map(
            (a) =>
              `<a class="nav-aba" href="${esc(urlComChave(a.href))}" ${
                a.id === paginaAtiva ? 'aria-current="page"' : ""
              }>${esc(a.rotulo)}</a>`
          )
          .join("")}
      </nav>
      <div class="status-pilula" id="pilula-status" data-ok="false">
        <span class="status-ponto"></span>
        <span id="texto-status">carregando…</span>
      </div>
    </div>
  `;
}

export function atualizarStatusGlobal(isoGerado, detalheExtra = "") {
  const pilula = document.getElementById("pilula-status");
  const txt = document.getElementById("texto-status");
  const sub = document.getElementById("subtitulo-rodada");
  if (pilula) pilula.dataset.ok = "true";
  if (txt) txt.textContent = formatarDataRelativa(isoGerado);
  if (sub && detalheExtra) sub.textContent = detalheExtra;
}
