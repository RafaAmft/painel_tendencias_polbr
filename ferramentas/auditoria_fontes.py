"""Auditoria das fontes Bluesky e Telegram do painel_tendencias_polbr.

Para cada conta de config/fontes_redes.json, diz POR QUE ela entrega ou não entrega posts,
em vez de só "0 itens". Reproduz a regra do coletor (janela 72 h, sem reposts, limite 15)
e compara com o que a conta realmente publicou.

Uso (na raiz do repositório):
    python3 ferramentas/auditoria_fontes.py [config/fontes_redes.json] [dados/auditoria/redes.json]

Diferente do diagnóstico que o coletor grava a cada rodada (que só vê o que o coletor lê), esta auditoria
lê até 100 posts por conta no Bluesky e mostra quanto o coletor deixa de fora. Não usa chave nem login.
"""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

JANELA_H = 72
LIMITE_COLETOR = 15
UA = {"User-Agent": "Mozilla/5.0 (painel-polbr; auditoria de fontes)"}
AGORA = datetime.now(timezone.utc)
CORTE = AGORA - timedelta(hours=JANELA_H)


def get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            corpo = e.read().decode("utf-8", "replace")
            if e.code in (429, 502, 503) and tentativa < 2:
                time.sleep(3 * (tentativa + 1))
                continue
            return e.code, url, corpo
        except Exception as e:  # rede, timeout
            if tentativa < 2:
                time.sleep(2)
                continue
            return None, url, f"{type(e).__name__}: {e}"


def data(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def horas(dt):
    return round((AGORA - dt).total_seconds() / 3600, 1) if dt else None


def audita_bluesky(c):
    conta = c["conta"]
    r = {"rede": "Bluesky", "conta": conta, "nome": c.get("nome"), "campo": c.get("campo")}
    st, _, corpo = get("https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?" + urllib.parse.urlencode({"actor": conta}))
    if st != 200:
        r["status"] = "PERFIL_NAO_EXISTE" if st == 400 else "ERRO_API"
        r["detalhe"] = f"HTTP {st}: {corpo[:120]}"
        return r
    p = json.loads(corpo)
    r["handle_atual"] = p.get("handle")
    r["posts_total"] = p.get("postsCount")
    r["seguidores"] = p.get("followersCount")
    if p.get("handle") and p["handle"].lower() != conta.lower():
        r["handle_mudou"] = True

    qs = urllib.parse.urlencode({"actor": conta, "limit": 100, "filter": "posts_no_replies"})
    st, _, corpo = get(f"https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?{qs}")
    if st != 200:
        r["status"] = "ERRO_FEED"
        r["detalhe"] = f"HTTP {st}: {corpo[:120]}"
        return r
    feed = json.loads(corpo).get("feed") or []

    def proprio(e):
        return not e.get("reason")

    def dt_post(e):
        rec = (e.get("post") or {}).get("record") or {}
        return data(str(rec.get("createdAt") or e["post"].get("indexedAt") or ""))

    def tem_texto(e):
        post = e.get("post") or {}
        rec = post.get("record") or {}
        emb = post.get("embed") or {}
        ext = emb.get("external") or (emb.get("media") or {}).get("external") or {}
        return bool((rec.get("text") or "").strip() or ext.get("title"))

    proprios = [e for e in feed if proprio(e)]
    reposts = len(feed) - len(proprios)
    datas = [d for d in (dt_post(e) for e in proprios) if d]
    ultimo = max(datas) if datas else None
    na_janela = [e for e in proprios if (dt_post(e) or CORTE) >= CORTE]
    na_janela_txt = [e for e in na_janela if tem_texto(e)]
    # o que o coletor realmente vê: só os 15 primeiros do feed
    vistos = [e for e in feed[:LIMITE_COLETOR] if proprio(e) and (dt_post(e) or CORTE) >= CORTE and tem_texto(e)]

    r.update({
        "feed_lido": len(feed), "reposts_no_feed": reposts, "proprios_no_feed": len(proprios),
        "ultimo_post_h": horas(ultimo), "proprios_72h": len(na_janela),
        "proprios_72h_com_texto": len(na_janela_txt), "coletor_pega": len(vistos),
    })
    if not feed:
        r["status"] = "SEM_POSTS"
    elif not proprios:
        r["status"] = "SO_REPOSTS"
    elif not na_janela:
        r["status"] = "INATIVA_72H"
    elif not na_janela_txt:
        r["status"] = "SO_MIDIA_SEM_TEXTO"
    elif len(vistos) < len(na_janela_txt):
        r["status"] = "OK_MAS_CORTADO_PELO_LIMITE"
    else:
        r["status"] = "OK"
    return r


RE_DATA = re.compile(r'<time[^>]*datetime="([^"]+)"')
RE_TEXTO = re.compile(r'class="[^"]*tgme_widget_message_text')


def audita_telegram(c):
    conta = c["conta"].lstrip("@")
    r = {"rede": "Telegram", "conta": conta, "nome": c.get("nome"), "campo": c.get("campo")}
    st, final, pagina = get(f"https://t.me/s/{conta}")
    if st != 200:
        r["status"] = "ERRO_HTTP"
        r["detalhe"] = f"HTTP {st}: {pagina[:120]}"
        return r
    if "/s/" not in final:
        # o Telegram redireciona para t.me/<conta> quando o canal não tem prévia pública (privado, grupo, bot ou inexistente)
        r["status"] = "SEM_PREVIA_PUBLICA"
        return r
    blocos = pagina.split("tgme_widget_message_wrap")[1:]
    if not blocos:
        r["status"] = "PAGINA_SEM_MENSAGENS"
        r["detalhe"] = "canal inexistente ou vazio" if "tgme_page_title" not in pagina else "página sem mensagens"
        return r
    datas = [data(m.group(1)) for b in blocos if (m := RE_DATA.search(b))]
    datas = [d for d in datas if d]
    ultimo = max(datas) if datas else None
    def na_janela(b):
        m = RE_DATA.search(b)
        d = data(m.group(1)) if m else None
        return bool(d and d >= CORTE)
    janela = [b for b in blocos if na_janela(b)]
    janela_txt = [b for b in janela if RE_TEXTO.search(b)]
    vistos = [b for b in blocos[-18:] if na_janela(b) and RE_TEXTO.search(b)]
    r.update({"mensagens_na_pagina": len(blocos), "ultimo_post_h": horas(ultimo), "proprios_72h": len(janela),
              "proprios_72h_com_texto": len(janela_txt), "coletor_pega": len(vistos)})
    if not janela:
        r["status"] = "INATIVA_72H"
    elif not janela_txt:
        r["status"] = "SO_MIDIA_SEM_TEXTO"
    else:
        r["status"] = "OK"
    return r


def main():
    entrada = sys.argv[1] if len(sys.argv) > 1 else "config/fontes_redes.json"
    destino = sys.argv[2] if len(sys.argv) > 2 else "dados/auditoria/redes.json"
    import os
    os.makedirs(os.path.dirname(destino) or ".", exist_ok=True)
    contas = json.load(open(entrada, encoding="utf-8"))
    tarefas = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for c in contas:
            if c.get("rede") == "Bluesky":
                tarefas.append(pool.submit(audita_bluesky, c))
            elif c.get("rede") == "Telegram":
                tarefas.append(pool.submit(audita_telegram, c))
        res = [t.result() for t in tarefas]
    json.dump({"medido_em": AGORA.isoformat(), "janela_h": JANELA_H, "contas": res},
              open(destino, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"resultado conta a conta em {destino}")
    from collections import Counter
    for rede in ("Bluesky", "Telegram"):
        rr = [x for x in res if x["rede"] == rede]
        print(f"\n== {rede}: {len(rr)} contas")
        for st, n in Counter(x["status"] for x in rr).most_common():
            print(f"  {st:28} {n}")
        print("  posts que o coletor pega:", sum(x.get("coletor_pega", 0) for x in rr),
              "| posts próprios com texto nas 72h:", sum(x.get("proprios_72h_com_texto", 0) for x in rr))


if __name__ == "__main__":
    main()
