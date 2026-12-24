"""Contrôle qualité des données → checks.json (deuxième source pour tout le terminal).

- Marchés (data.json) : indices, VIX, changes G10, pétrole, bitcoin et dollar comparés à FRED ;
  indices hors États-Unis et or comparés à Stooq.
- Actions : les titres de data.json et les 12 plus gros mouvements du catalogue comparés à Finnhub.
- Devises EM : contrôle fait par build_daily.py (BCE, FRED, TRM), recopié ici pour l'affichage.
- News : une info n'est « confirmée » que si au moins deux sources différentes en parlent.
Une valeur « check » dans checks.json fait afficher « To check » à côté du cours sur le site.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import second_source as ss

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "checks.json"
NOW = datetime.now(timezone.utc)

# symbole du terminal : (ticker Yahoo, source, identifiant, mode de comparaison, tolérance)
# mode « level » = écart de niveau en % ; « change » = écart entre variations du jour, en points de %
QUOTES = {
    "SPX": ("^GSPC", "FRED", "SP500", "level", 0.3),
    "DJI": ("^DJI", "FRED", "DJIA", "level", 0.3),
    "NDX": ("^NDX", "FRED", "NASDAQ100", "level", 0.3),
    "VIX": ("^VIX", "FRED", "VIXCLS", "level", 2.0),
    "N225": ("^N225", "FRED", "NIKKEI225", "level", 0.3),
    "EURUSD": ("EURUSD=X", "FRED", "DEXUSEU", "level", 0.6),
    "USDJPY": ("JPY=X", "FRED", "DEXJPUS", "level", 0.6),
    "GBPUSD": ("GBPUSD=X", "FRED", "DEXUSUK", "level", 0.6),
    "BRENT": ("BZ=F", "FRED", "DCOILBRENTEU", "change", 3.0),
    "CL": ("CL=F", "FRED", "DCOILWTICO", "change", 3.0),
    "BTC": ("BTC-USD", "FRED", "CBBTCUSD", "level", 3.0),
    "DXY": ("DX-Y.NYB", "FRED", "DTWEXBGS", "change", 0.5),
    "DAX": ("^GDAXI", "Stooq", "^dax", "level", 0.3),
    "CAC": ("^FCHI", "Stooq", "^cac", "level", 0.3),
    "UKX": ("^FTSE", "Stooq", "^ukx", "level", 0.3),
    "HSI": ("^HSI", "Stooq", "^hsi", "level", 0.3),
    "SHCOMP": ("000001.SS", "Stooq", "^shc", "level", 0.3),
    "XAU": ("GC=F", "Stooq", "xauusd", "change", 1.0),
}
STOP = set("with from that this have will after over amid into says said than their about more what when they were "
           "been year years week could would also most just your which while under first market markets stocks shares "
           "news live update latest dans pour avec plus sont mais leur cette entre apres depuis".split())


def log(*a):
    print("[checks]", *a, flush=True)


def quotes_check() -> dict:
    import yfinance as yf
    tickers = [v[0] for v in QUOTES.values()]
    try:
        data = yf.download(tickers, period="1mo", interval="1d", group_by="ticker", progress=False, threads=True,
                           auto_adjust=False)
    except Exception as ex:
        log("Yahoo indisponible :", ex)
        return {}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(6) as ex:                 # FRED en parallèle ; Stooq à la suite (arrêt à la 1re panne)
        fred = dict(zip([k for k, v in QUOTES.items() if v[1] == "FRED"],
                        ex.map(lambda v: ss.fred_series(v[2]), [v for v in QUOTES.values() if v[1] == "FRED"])))
    out = {}
    for sym, (yt, src, sid, mode, tol) in QUOTES.items():
        try:
            y = data[yt]["Close"].dropna()
        except Exception:
            y = pd.Series(dtype=float)
        o = fred[sym] if src == "FRED" else ss.stooq(sid)
        r = ss.compare(y, o, tol, mode)
        r["source"] = f"{src} {sid}"
        out[sym] = r
    return out


def stocks_check() -> dict:
    syms = ["NVDA", "ASTS"]
    try:
        items = json.loads((ROOT / "universe.json").read_text(encoding="utf-8"))["items"]
        movers = sorted((x for x in items if x.get("c") == "Action" and x.get("pct") is not None
                         and re.fullmatch(r"[A-Z]{1,5}", x.get("s", ""))), key=lambda x: -abs(x["pct"]))[:12]
        syms += [x["s"] for x in movers if x["s"] not in syms]
        uni = {x["s"]: x for x in items}
    except Exception:
        uni = {}
    try:
        quotes = json.loads((ROOT / "data.json").read_text(encoding="utf-8")).get("quotes", {})
    except Exception:
        quotes = {}
    out = {}
    for s in syms:
        y = quotes.get(s) or uni.get(s)
        if not y or y.get("p") is None:
            continue
        f = ss.finnhub_quote(s)
        if not f:
            out[s] = {"status": "n/a", "source": "Finnhub"}
            continue
        # Les deux sources ne sont pas forcément sur la même séance : on compare des clôtures de même date.
        y_date = str(y.get("ts") or "")[:10]
        f_date = datetime.fromtimestamp(f.get("t") or 0, timezone.utc).strftime("%Y-%m-%d") if f.get("t") else ""
        y_prev = y.get("prev") or (y["p"] / (1 + y["pct"] / 100) if y.get("pct") is not None else None)
        if y_date and f_date and y_date == f_date:
            dev = abs(y["p"] / f["c"] - 1) * 100
            dev_prev = abs(y_prev / f["pc"] - 1) * 100 if y_prev and f.get("pc") else None
            status = "check" if dev > 2 or (dev_prev is not None and dev_prev > 0.5) else "ok"
            note = "same session"
        elif y_date and f_date and y_date < f_date and f.get("pc"):
            dev, dev_prev = abs(y["p"] / f["pc"] - 1) * 100, None
            status = "check" if dev > 0.5 else "ok"
            note = "Yahoo close vs Finnhub previous close"
        else:
            out[s] = {"status": "n/a", "source": "Finnhub", "note": "sessions do not match"}
            continue
        out[s] = {"status": status, "source": "Finnhub", "yahoo": round(y["p"], 4), "other": round(f["c"], 4),
                  "dev": round(dev, 2), "prev_dev": round(dev_prev, 2) if dev_prev is not None else None,
                  "yahoo_date": y_date, "other_date": f_date, "note": note}
    return out


def words(h: str) -> set:
    t = re.sub(r"[^a-z0-9 ]", " ", h.lower())
    return {w for w in t.split() if len(w) >= 4 and w not in STOP}


def news_check() -> dict:
    try:
        news = json.loads((ROOT / "data.json").read_text(encoding="utf-8")).get("news", [])
    except Exception:
        return {}
    cutoff = NOW - timedelta(hours=24)
    recent = []
    for n in news:
        try:
            if datetime.fromisoformat(n["ts"].replace("Z", "+00:00")) >= cutoff:
                recent.append(n)
        except Exception:
            continue
    prov = lambda n: (n.get("src") or "").split(" — ")[0]
    W = [words(n["h"]) for n in recent]
    clusters, used = [], set()
    for i, n in enumerate(recent):
        if i in used:
            continue
        group = [i]
        for j in range(i + 1, len(recent)):
            if j in used:
                continue
            common = len(W[i] & W[j])
            if common >= 3 or (common >= 2 and common / max(1, min(len(W[i]), len(W[j]))) >= 0.5):
                group.append(j)
        srcs = sorted({prov(recent[k]) for k in group})
        if len(srcs) >= 2:
            used.update(group)
            clusters.append({"headline": n["h"], "sources": srcs, "count": len(group)})
    clusters.sort(key=lambda c: -len(c["sources"]))
    return {"last_24h": len(recent), "sources": len({prov(n) for n in recent}),
            "confirmed": sum(c["count"] for c in clusters), "top": clusters[:8]}


def main():
    out = {"generated_at": NOW.isoformat(timespec="seconds"),
           "rules": {"level": "gap between the two closes, in %", "change": "gap between the two daily changes, in points",
                     "check": "the latest common day is above the tolerance: the value is flagged on the site",
                     "history": "one of the last 20 common days was above twice the tolerance"}}
    try:
        out["quotes"] = quotes_check()
    except Exception as ex:
        log("marchés :", ex)
    try:
        out["stocks"] = stocks_check()
    except Exception as ex:
        log("actions :", ex)
    try:
        out["fx_em"] = json.loads((ROOT / "daily.json").read_text(encoding="utf-8")).get("fx_check", {})
    except Exception:
        out["fx_em"] = {}
    try:
        out["news"] = news_check()
    except Exception as ex:
        log("news :", ex)
    flagged = [k for part in ("quotes", "stocks", "fx_em") for k, v in (out.get(part) or {}).items()
               if v.get("status") == "check"]
    out["flagged"] = flagged
    OUT.write_text(json.dumps(out, ensure_ascii=False, default=float), encoding="utf-8")
    log(f"checks.json : {sum(len(out.get(p) or {}) for p in ('quotes', 'stocks', 'fx_em'))} séries contrôlées, "
        f"à vérifier : {flagged or 'aucune'}")


if __name__ == "__main__":
    main()
