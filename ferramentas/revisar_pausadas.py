"""Reconfere as contas pausadas (`"ativo": false`) e diz quais voltaram a publicar.

Os coletores não leem contas pausadas, então só esta ferramenta percebe quando uma delas volta. Para cada uma, busca a
publicação mais recente por um caminho público, sem chave nem login:
- YouTube: feed RSS do canal;
- Kwai: página pública do perfil (datas no estado da página);
- Bluesky: `getAuthorFeed` (posts próprios, sem respostas);
- Telegram: prévia pública `t.me/s/`.

Uso, na raiz do repositório:
    python3 ferramentas/revisar_pausadas.py [--dias 30] [dados/auditoria/pausadas.json]

Contas com publicação nos últimos `--dias` aparecem como VOLTOU; reative-as apagando `ativo`, `pausada_em` e
`motivo_pausa` na config. Nada é alterado automaticamente.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

CONFIG = "config"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36",
      "Accept-Language": "pt-BR,pt;q=0.9"}
AGORA = datetime.now(timezone.utc)


def _get(url: str) -> tuple[int | None, str]:
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503) and tentativa < 2:
                time.sleep(5)
                continue
            return e.code, ""
        except Exception as e:  # rede, timeout
            if tentativa < 2:
                time.sleep(2)
                continue
            return None, str(e)
    return None, ""


def _dias_iso(iso: str) -> float | None:
    try:
        return round((AGORA - datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds() / 86400, 1)
    except ValueError:
        return None


def ultimo_youtube(c: dict) -> tuple[float | None, str | None]:
    st, xml = _get(f"https://www.youtube.com/feeds/videos.xml?channel_id={c['channel_id']}")
    if st != 200:
        return None, f"HTTP {st}"
    datas = [d for d in (_dias_iso(p) for p in re.findall(r"<published>(.*?)</published>", xml)[1:]) if d is not None]
    return (min(datas) if datas else None), None


def ultimo_kwai(c: dict) -> tuple[float | None, str | None]:
    st, pag = _get(f"https://www.kwai.com/@{c['conta']}")
    if st != 200:
        return None, f"HTTP {st}"
    ts = [int(x) for x in re.findall(r"timestamp[\"']?\s*:\s*(1[6-9]\d{11})", pag)]
    if not ts:
        return None, "página sem datas (bloqueio ou perfil vazio)"
    return round((AGORA.timestamp() * 1000 - max(ts)) / 86400000, 1), None


def ultimo_bluesky(c: dict) -> tuple[float | None, str | None]:
    q = urllib.parse.urlencode({"actor": c["conta"], "limit": 5, "filter": "posts_no_replies"})
    st, corpo = _get(f"https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?{q}")
    if st != 200:
        return None, f"HTTP {st}"
    datas = []
    for e in json.loads(corpo).get("feed", []):
        quando = (e.get("reason") or {}).get("indexedAt") or (e["post"].get("record") or {}).get("createdAt")
        if quando and _dias_iso(quando) is not None:
            datas.append(_dias_iso(quando))
    return (min(datas) if datas else None), None


def ultimo_telegram(c: dict) -> tuple[float | None, str | None]:
    st, pag = _get(f"https://t.me/s/{c['conta'].lstrip('@')}")
    if st != 200:
        return None, f"HTTP {st}"
    datas = [d for d in (_dias_iso(x) for x in re.findall(r'<time[^>]*datetime="([^"]+)"', pag)) if d is not None]
    return (min(datas) if datas else None), None


def pausadas() -> list[tuple[str, str, dict]]:
    """(rede, arquivo, conta) de todas as contas com `"ativo": false`."""
    saida = []
    for arquivo, rede_fixa in (("fontes_youtube.json", "YouTube"), ("fontes_kwai.json", "Kwai"), ("fontes_redes.json", None)):
        with open(os.path.join(CONFIG, arquivo), encoding="utf-8") as f:
            for c in json.load(f):
                if c.get("ativo", True) is False:
                    saida.append((rede_fixa or c["rede"], arquivo, c))
    return saida


LEITORES = {"YouTube": ultimo_youtube, "Kwai": ultimo_kwai, "Bluesky": ultimo_bluesky, "Telegram": ultimo_telegram}


def main() -> None:
    args = sys.argv[1:]
    dias = 30.0
    if "--dias" in args:
        i = args.index("--dias")
        dias = float(args[i + 1])
        del args[i:i + 2]
    destino = args[0] if args else "dados/auditoria/pausadas.json"

    def um(item: tuple[str, str, dict]) -> dict:
        rede, arquivo, c = item
        ultimo, erro = LEITORES[rede](c)
        time.sleep(1.0 if rede == "Kwai" else 0.2)
        situacao = "ERRO" if erro else ("VOLTOU" if ultimo is not None and ultimo <= dias else "PARADA")
        return {"rede": rede, "arquivo": arquivo, "conta": c.get("conta") or c.get("handle"), "nome": c.get("nome"),
                "campo": c.get("campo"), "pausada_em": c.get("pausada_em"), "ultimo_post_dias": ultimo,
                "situacao": situacao, "erro": erro}

    lista = pausadas()
    with ThreadPoolExecutor(max_workers=4) as pool:
        res = list(pool.map(um, lista))
    os.makedirs(os.path.dirname(destino) or ".", exist_ok=True)
    with open(destino, "w", encoding="utf-8") as f:
        json.dump({"medido_em": AGORA.isoformat(), "limite_dias": dias, "contas": res}, f, ensure_ascii=False, indent=1)

    print(f"{len(res)} contas pausadas conferidas; resultado em {destino}")
    for situacao in ("VOLTOU", "ERRO"):
        grupo = [r for r in res if r["situacao"] == situacao]
        if grupo:
            print(f"\n== {situacao} ({len(grupo)})")
            for r in grupo:
                detalhe = r["erro"] or f"último post há {r['ultimo_post_dias']} dias"
                print(f"  {r['rede']:9} {r['conta']:40} {r['campo'] or '':12} {detalhe}")
    print(f"\nParadas: {sum(1 for r in res if r['situacao'] == 'PARADA')}")


if __name__ == "__main__":
    main()
