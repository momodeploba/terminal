"""EM Daily — newsletter quotidienne EM macro + alertes « trade idea ».

Tourne à chaque passage du robot (toutes les ~10 min) :
  1. télécharge 2 ans de cours (14 devises EM + facteurs globaux) sur Yahoo, et le COT de la CFTC ;
  2. calcule les signaux : cassures de range, mouvements anormaux, divergences devise / facteur,
     régime de risque, positionnement extrême ;
  3. transforme les meilleurs signaux en idées de trade (entrée, stop, objectif) ;
  4. envoie un e-mail d'alerte quand un NOUVEAU signal fort apparaît (une seule fois par signal) ;
  5. une fois par jour ouvré (à partir de 06:30, heure de Londres), écrit la newsletter « EM Daily »
     et l'envoie par e-mail.
Tout est publié dans daily.json (lu par l'onglet Millennium du site).

E-mail (facultatif) : secrets GitHub GMAIL_USER, GMAIL_APP_PASSWORD (mot de passe d'application Google)
et NEWSLETTER_TO (destinataires séparés par des virgules ; par défaut GMAIL_USER).
Tests en local sans réseau : DAILY_FAKE=1 python scripts/build_daily.py
Forcer la newsletter (bouton « Run workflow ») : DAILY_FORCE=true
Les signaux sont des règles appliquées à des données publiques et différées : projet pédagogique,
pas un conseil en investissement.
"""
from __future__ import annotations

import html
import json
import math
import os
import smtplib
import ssl
from datetime import date, datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import second_source
import track

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "daily.json"
TRACK = ROOT / "track.json"          # suivi en direct des idées (ce script)
BACKTEST = ROOT / "backtest.json"    # backtest et calibrage (scripts/build_backtest.py, une fois par jour)
HL: dict = {}                        # plus hauts / plus bas quotidiens par devise, pour noter les idées
DEFAULT_PARAMS = {"div_z": 2.0, "k": 1.0, "h": 10}


def load_params() -> dict:
    """Réglages des idées : ceux par défaut, sauf si le backtest a validé un meilleur jeu hors échantillon."""
    try:
        cal = json.loads(BACKTEST.read_text(encoding="utf-8")).get("calibration", {})
        if cal.get("adopted") and cal.get("active"):
            return DEFAULT_PARAMS | cal["active"]
    except Exception:
        pass
    return dict(DEFAULT_PARAMS)
NOW = datetime.now(timezone.utc)
LON = ZoneInfo("Europe/London")
NOW_LON = NOW.astimezone(LON)
TODAY = NOW_LON.date()
SITE = os.environ.get("SITE_URL", "https://momodeploba.github.io/terminal/#millennium")
FAKE = os.environ.get("DAILY_FAKE") == "1"
FORCE = os.environ.get("DAILY_FORCE", "").lower() in ("1", "true", "yes")
SEND_AT = (6, 30)            # heure de Londres
MAX_ALERT_MAILS = 4          # par jour

NAMES = {"BRL": "Brazilian real", "MXN": "Mexican peso", "COP": "Colombian peso", "CLP": "Chilean peso",
         "ZAR": "South African rand", "TRY": "Turkish lira", "PLN": "Polish zloty", "HUF": "Hungarian forint",
         "ILS": "Israeli shekel", "INR": "Indian rupee", "KRW": "Korean won", "IDR": "Indonesian rupiah",
         "TWD": "Taiwan dollar", "CNH": "offshore yuan"}
COUNTRY = {"BRL": "Brazil", "MXN": "Mexico", "COP": "Colombia", "CLP": "Chile", "ZAR": "South Africa",
           "TRY": "Turkey", "PLN": "Poland", "HUF": "Hungary", "ILS": "Israel", "INR": "India", "KRW": "South Korea",
           "IDR": "Indonesia", "TWD": "Taiwan", "CNH": "China"}
REGION_LABEL = {"LatAm": "Latin America", "CEEMEA": "CEEMEA", "Asia": "Asia"}

# Facteurs globaux (tickers Yahoo)
DRIVERS = {"DXY": "DX-Y.NYB", "UST 10Y": "^TNX", "VIX": "^VIX", "S&P 500": "^GSPC", "Brent": "BZ=F",
           "Copper": "HG=F", "Gold": "GC=F", "Semis (SOX)": "^SOX", "EM equities (EEM)": "EEM",
           "EM sovereign debt (EMB)": "EMB", "EUR/USD": "EURUSD=X"}
# Le facteur qui « explique » d'habitude chaque devise (relation estimée sur un an, signe compris)
CCY_DRIVER = {"CLP": "Copper", "COP": "Brent", "ZAR": "Gold", "MXN": "S&P 500", "BRL": "EM equities (EEM)",
              "KRW": "Semis (SOX)", "TWD": "Semis (SOX)", "PLN": "EUR/USD", "HUF": "EUR/USD", "ILS": "S&P 500",
              "INR": "Brent", "IDR": "EM equities (EEM)", "CNH": "DXY"}
DRIVER_WORD = {"Copper": "copper", "Brent": "oil", "Gold": "gold", "S&P 500": "US equities",
               "EM equities (EEM)": "EM equities", "Semis (SOX)": "chip stocks", "EUR/USD": "the euro",
               "DXY": "the dollar index"}
HIGH_BETA = ["ZAR", "BRL", "MXN", "COP", "CLP", "HUF"]
CCY_WORD = {"BRL": "real", "MXN": "peso", "COP": "peso", "CLP": "peso", "ZAR": "rand", "TRY": "lira", "PLN": "zloty",
            "HUF": "forint", "ILS": "shekel", "INR": "rupee", "IDR": "rupiah", "KRW": "won", "TWD": "taiwan dollar",
            "CNH": "yuan"}
ADJ = {"BRL": "brazil", "MXN": "mexic", "COP": "colombia", "CLP": "chile", "ZAR": "south africa", "TRY": "turk",
       "PLN": "poland|polish", "HUF": "hungar", "ILS": "israel", "INR": "india", "IDR": "indonesia", "KRW": "korea",
       "TWD": "taiwan", "CNH": "china|chinese|pboc"}
MACRO_WORDS = ("rate", "inflation", "currency", "central bank", "bond", "gdp", "deficit", "budget", "debt", "growth",
               "tariff", "election", "fiscal", "imf", "rating", "fx", "yield", "economy", "economic", "trade", "export")
COT_CODES = {"MXN": "095741", "BRL": "102741", "ZAR": "122741"}


def log(*a):
    print("[daily]", *a, flush=True)


# ─────────────────────────────── Données ────────────────────────────────────

def fake_prices(seed: dict):
    """Marché simulé (tests hors ligne) : marches aléatoires liées aux facteurs + une divergence et une cassure."""
    rng = np.random.default_rng(7)
    idx = pd.bdate_range(end=TODAY, periods=500)
    drv = {}
    for k in DRIVERS:
        start = {"VIX": 16, "UST 10Y": 4.2, "DXY": 100}.get(k, 100)
        drv[k] = pd.Series(start * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))), index=idx)
    drv["VIX"].iloc[-1] = drv["VIX"].iloc[-2] * 1.22
    ccy = {}
    for c in seed["currencies"]:
        d = drv[CCY_DRIVER.get(c, "DXY")]
        dr = np.log(d).diff().fillna(0).values
        r = -0.4 * dr + rng.normal(0, 0.004, len(idx))
        if c == "CLP":
            r[-20:] += 0.0035            # le peso chilien baisse alors que le cuivre ne bouge pas
        if c == "ZAR":
            r[-3:] += 0.012              # cassure du range
        base = {"KRW": 1400, "IDR": 16300, "COP": 3900, "CLP": 940, "INR": 88, "HUF": 340}.get(c, 5)
        ccy[c] = pd.Series(base * np.exp(np.cumsum(r)), index=idx)
        HL[c] = pd.DataFrame({"high": ccy[c] * 1.003, "low": ccy[c] * 0.997})
    return ccy, drv


def load_prices(seed: dict):
    if FAKE:
        return fake_prices(seed)
    import yfinance as yf
    cur = seed["currencies"]
    tickers = [m["yahoo"] for m in cur.values()] + list(DRIVERS.values())
    data = yf.download(tickers, period="2y", interval="1d", group_by="ticker", progress=False, threads=True,
                       auto_adjust=False)

    def close(t):
        try:
            return data[t]["Close"].dropna()
        except Exception:
            return pd.Series(dtype=float)

    ccy, drv = {}, {}
    for c, m in cur.items():
        s = close(m["yahoo"])
        for alt in m.get("yahoo_alt", []) if len(s) < 250 else []:
            try:
                s = yf.download(alt, period="2y", interval="1d", progress=False)["Close"].squeeze().dropna()
            except Exception:
                continue
            if len(s) >= 250:
                break
        if len(s) >= 250:
            ccy[c] = s[s > 0]
            try:
                hl = data[m["yahoo"]][["High", "Low"]].reindex(ccy[c].index)
                HL[c] = pd.DataFrame({"high": hl["High"].fillna(ccy[c]), "low": hl["Low"].fillna(ccy[c])})
            except Exception:
                HL[c] = pd.DataFrame({"high": ccy[c], "low": ccy[c]})
    for k, t in DRIVERS.items():
        s = close(t)
        if len(s) >= 100:
            if k == "UST 10Y" and float(s.median()) > 20:   # ancien format Yahoo (rendement × 10)
                s = s / 10
            drv[k] = s
    log(f"prix : {len(ccy)} devises, {len(drv)} facteurs")
    return ccy, drv


def load_cot() -> dict:
    if FAKE:
        return {"MXN": {"date": str(TODAY - timedelta(days=4)), "pct_oi": 31.0, "rank": 94, "chg": 8000}}
    import requests
    codes = ",".join(f"'{c}'" for c in COT_CODES.values())
    r = requests.get("https://publicreporting.cftc.gov/resource/6dca-aqww.json", timeout=40, params={
        "$select": "cftc_contract_market_code,report_date_as_yyyy_mm_dd,noncomm_positions_long_all,"
                   "noncomm_positions_short_all,open_interest_all",
        "$where": f"cftc_contract_market_code in({codes}) AND report_date_as_yyyy_mm_dd > '{TODAY - timedelta(days=3 * 366)}'",
        "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 2000})
    r.raise_for_status()
    by = {}
    for x in r.json():
        try:
            net = float(x["noncomm_positions_long_all"]) - float(x["noncomm_positions_short_all"])
            by.setdefault(x["cftc_contract_market_code"], []).append(
                (x["report_date_as_yyyy_mm_dd"][:10], net, float(x["open_interest_all"])))
        except (KeyError, ValueError, TypeError):
            continue
    out = {}
    for c, code in COT_CODES.items():
        h = sorted(by.get(code, []))
        if len(h) < 30:
            continue
        ratios = [n / oi for _, n, oi in h if oi]
        last = ratios[-1]
        out[c] = {"date": h[-1][0], "pct_oi": round(last * 100, 1),
                  "rank": round(sum(v <= last for v in ratios) / len(ratios) * 100),
                  "chg": round(h[-1][1] - h[-2][1])}
    log(f"COT : {len(out)} devises")
    return out


def load_news(ccys: list[str], limit: int = 6) -> list[dict]:
    """Titres du jour (Google News RSS) : on ne garde que le titre, la source et le lien."""
    if FAKE:
        return [{"ccy": c, "title": f"{COUNTRY[c]}: sample headline about the {NAMES[c]}", "source": "Sample",
                 "link": "https://news.google.com"} for c in ccys[:3]]
    import feedparser
    out, seen = [], set()
    for c in ccys:
        q = f'"{COUNTRY[c]}" (central bank OR currency OR inflation OR rates) when:1d'
        url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-GB&gl=GB&ceid=GB:en"
        try:
            feed = feedparser.parse(url)
        except Exception as e:
            log("news", c, e)
            continue
        for e in feed.entries[:10]:
            title = e.get("title", "")
            src = e.get("source", {}).get("title", "") if isinstance(e.get("source"), dict) else ""
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            key = title.lower()[:60]
            low = title.lower()
            about = any(w in low for w in ADJ[c].split("|")) or CCY_WORD[c] in low
            if not title or key in seen or not about or not any(w in low for w in MACRO_WORDS + (CCY_WORD[c],)):
                continue
            seen.add(key)
            out.append({"ccy": c, "title": title, "source": src, "link": e.get("link", "")})
            break
        if len(out) >= limit:
            break
    return out


# ─────────────────────────────── Signaux ────────────────────────────────────

def pct(a, b):
    return (a / b - 1) * 100


def em_view(chg_usd_ccy: float) -> float:
    """Variation de la devise EM contre le dollar (+ = la devise EM s'apprécie)."""
    return (1 / (1 + chg_usd_ccy / 100) - 1) * 100


def ccy_stats(s: pd.Series) -> dict:
    r = np.log(s).diff().dropna()
    last = float(s.iloc[-1])
    sd = float(r.iloc[-253:-1].std())
    roll = (r.rolling(21).std() * math.sqrt(252) * 100).dropna()
    vol1m = float(roll.iloc[-1])
    st = {"last": last, "date": s.index[-1].strftime("%Y-%m-%d"),
          "chg1d": pct(last, s.iloc[-2]), "chg1w": pct(last, s.iloc[-6]), "chg1m": pct(last, s.iloc[-22]),
          "z": float(r.iloc[-1] / sd) if sd else 0.0, "sig_d": float(r.iloc[-60:].std()),
          "hi63": float(s.iloc[-64:-1].max()), "lo63": float(s.iloc[-64:-1].min()),
          "hi252": float(s.iloc[-253:-1].max()), "lo252": float(s.iloc[-253:-1].min()),
          "ma50": float(s.iloc[-50:].mean()), "ma200": float(s.iloc[-200:].mean()),
          "vol1m": vol1m, "vol_pct": float((roll.iloc[-252:] <= vol1m).mean() * 100)}
    st["em1d"], st["em1w"], st["em1m"] = em_view(st["chg1d"]), em_view(st["chg1w"]), em_view(st["chg1m"])
    return st


def divergence(s: pd.Series, d: pd.Series, win: int = 20) -> dict | None:
    """Écart entre la devise et son facteur habituel sur 20 séances, en écarts-types.
    Le bêta est estimé sur l'année qui précède ces 20 séances (pour que l'écart ne fausse pas l'estimation)."""
    df = pd.concat([np.log(s).diff(), np.log(d).diff()], axis=1, join="inner").dropna().iloc[-290:]
    if len(df) < 170:
        return None
    y, x = df.iloc[:, 0], df.iloc[:, 1]
    fy, fx = y.iloc[:-win], x.iloc[:-win]
    var = float(fx.var())
    if not var:
        return None
    beta = float(fy.cov(fx) / var)
    alpha = float(fy.mean() - beta * fx.mean())
    rho = float(fy.corr(fx))
    resid = y - alpha - beta * x
    S = resid.rolling(win).sum().dropna()
    sd = float(S.iloc[:-win].std())
    if not sd:
        return None
    ccy_move = float(y.iloc[-win:].sum())
    drv_move = float(x.iloc[-win:].sum())
    implied = alpha * win + beta * drv_move
    return {"beta": beta, "rho": rho, "z": float(S.iloc[-1] / sd),
            "drv20": (math.exp(drv_move) - 1) * 100,
            "em20": (math.exp(-ccy_move) - 1) * 100,               # vue devise EM
            "em20_implied": (math.exp(-implied) - 1) * 100}


def regime(drv: dict) -> dict:
    def chg(k):
        s = drv.get(k)
        return pct(float(s.iloc[-1]), float(s.iloc[-2])) if s is not None and len(s) > 2 else None
    ust = drv.get("UST 10Y")
    ust_bp = (float(ust.iloc[-1]) - float(ust.iloc[-2])) * 100 if ust is not None and len(ust) > 2 else None
    g = {"vix": chg("VIX"), "dxy": chg("DXY"), "spx": chg("S&P 500"), "ust_bp": ust_bp,
         "vix_lvl": float(drv["VIX"].iloc[-1]) if "VIX" in drv else None}
    off = sum([(g["vix"] or 0) >= 15, (g["dxy"] or 0) >= 0.6, (g["ust_bp"] or 0) >= 12, (g["spx"] or 0) <= -1.5])
    on = (g["vix"] or 0) <= -10 and (g["spx"] or 0) >= 1
    g["state"] = "risk-off" if off >= 2 or (g["vix"] or 0) >= 20 else "risk-on" if on else "neutral"
    g["signals"] = off
    return g


def fmt_px(x: float) -> str:
    return f"{x:,.0f}" if x >= 1000 else f"{x:.2f}" if x >= 100 else f"{x:.3f}" if x >= 10 else f"{x:.4f}"


def levels(st: dict, side: str, k_stop: float = 1.0, rr: float = 1.5, horizon: int = 10) -> dict:
    """Stop = un mouvement « normal » sur l'horizon (vol quotidienne × √jours) ; objectif = 1,5 × le risque."""
    move = st["last"] * st["sig_d"] * math.sqrt(horizon) * k_stop
    sgn = 1 if side == "buy" else -1
    return {"entry": fmt_px(st["last"]), "stop": fmt_px(st["last"] - sgn * move),
            "target": fmt_px(st["last"] + sgn * rr * move), "rr": rr, "horizon": f"{horizon // 5}–{horizon // 5 + 1} weeks",
            "risk_pct": round(move / st["last"] * 100, 2),
            "e": st["last"], "s": st["last"] - sgn * move, "tg": st["last"] + sgn * rr * move, "h": horizon}


def upcoming(events: list[dict], holidays: list[dict], days: int = 7) -> list[dict]:
    end = TODAY + timedelta(days=days)
    out = []
    for e in events:
        d = date.fromisoformat(e["date"])
        if TODAY <= d <= end:
            out.append({"date": e["date"], "ccy": e["ccy"], "what": e["bank"], "kind": e.get("kind", "cb")})
    for h in holidays:
        d = date.fromisoformat(h["date"])
        if TODAY <= d <= end:
            out.append({"date": h["date"], "ccy": h["ccy"], "what": h["name"], "kind": "holiday",
                        "impact": h.get("impact", "")})
    return sorted(out, key=lambda x: (x["date"], x["kind"] != "cb"))


def build_ideas(stats: dict, divs: dict, reg: dict, cot: dict, cur: dict, events: list[dict], flags: dict,
                p: dict | None = None) -> list[dict]:
    p = p or DEFAULT_PARAMS
    ideas = []
    soon = {}
    for e in events:
        if e["kind"] == "cb" and (date.fromisoformat(e["date"]) - TODAY).days <= 3:
            soon.setdefault(e["ccy"], e)
    for c, st in stats.items():
        reg_name = REGION_LABEL.get(cur[c]["region"], cur[c]["region"])
        pair = f"USD/{c}"
        trend_up = st["last"] > st["ma50"] > st["ma200"]
        trend_dn = st["last"] < st["ma50"] < st["ma200"]
        cb = soon.get(c)
        # 1) Divergence devise / facteur → retour à la normale
        dv = divs.get(c)
        if dv and not flags.get(c) and abs(dv["z"]) >= p["div_z"] and abs(dv["rho"]) >= 0.25:
            side = "sell" if dv["z"] > 0 else "buy"      # z > 0 : USD/CCY trop haut par rapport au facteur
            against = (side == "sell" and trend_up) or (side == "buy" and trend_dn)
            score = min(abs(dv["z"]), 4) / 4 * 50 + abs(dv["rho"]) * 40 + (0 if against else 10) - (10 if cb else 0)
            ideas.append({"ccy": c, "kind": "divergence", "side": side, "pair": pair, "region": reg_name,
                          "score": round(score), "driver": CCY_DRIVER[c], "div": dv, "cb": cb,
                          "trade": levels(st, side, k_stop=p["k"], horizon=p["h"]), "against_trend": against})
        # 2) Cassure de range → suivi de tendance
        if not flags.get(c) and c != "TRY":      # la livre turque glisse en continu : une cassure n'y veut rien dire
            up = st["last"] > st["hi63"]
            dn = st["last"] < st["lo63"]
            if up or dn:
                side = "buy" if up else "sell"
                big = (up and st["last"] > st["hi252"]) or (dn and st["last"] < st["lo252"])
                aligned = (up and st["ma50"] > st["ma200"]) or (dn and st["ma50"] < st["ma200"])
                score = 40 + (15 if big else 0) + (10 if aligned else 0) - (10 if cb else 0)
                if up and c in HIGH_BETA and reg["state"] == "risk-off":
                    score += 10
                if c in cot and ((up and cot[c]["rank"] >= 85) or (dn and cot[c]["rank"] <= 15)):
                    score += 10       # positionnement encombré dans l'autre sens : le débouclage nourrit la cassure
                ideas.append({"ccy": c, "kind": "breakout", "side": side, "pair": pair, "region": reg_name,
                              "score": round(score), "big": big, "aligned": aligned, "cb": cb,
                              "trade": levels(st, side, k_stop=1.2 * p["k"], horizon=p["h"])})
    ideas.sort(key=lambda i: -i["score"])
    best = {}
    for i in ideas:                      # une seule idée par devise (la meilleure)
        best.setdefault(i["ccy"], i)
    return list(best.values())


# ─────────────────────────── Deuxième source et suivi ───────────────────────

def fx_official_check(ccy_px: dict) -> dict:
    """Compare les cours Yahoo aux cours officiels (BCE, FRED H.10, TRM colombien) sur les jours communs.
    Tolérance 1,5 % : les sources ne relèvent pas le cours à la même heure (14h15 à Francfort, midi à New York, clôture Yahoo)."""
    if FAKE:
        off = {c: ("Fake official", s.iloc[-60:] * (1.03 if c == "IDR" else 1.001)) for c, s in ccy_px.items() if c != "CLP"}
    else:
        try:
            off = second_source.official_fx(90)
        except Exception as ex:
            log("sources officielles indisponibles :", ex)
            off = {}
    out = {}
    for c, s in ccy_px.items():
        if c not in off:
            out[c] = {"status": "n/a", "source": "no free official source"}
            continue
        name, o = off[c]
        r = second_source.compare(s, o, 1.5)
        r["source"] = name
        out[c] = r
    bad = [c for c, r in out.items() if r["status"] == "check"]
    log(f"contrôle officiel FX : {sum(r['status'] != 'n/a' for r in out.values())} devises comparées, à vérifier : {bad or 'aucune'}")
    return out


def news_check(ccy: str, d0: str, d1: str) -> dict:
    """Titres « forts » sur le pays pendant la vie d'une idée perdue (Google News, dates incluses)."""
    if FAKE:
        return {"count": 0, "items": []}
    import feedparser
    end = (date.fromisoformat(d1) + timedelta(days=1)).isoformat()
    q = (f'"{COUNTRY[ccy]}" (intervention OR "central bank" OR election OR downgrade OR sanctions OR tariff '
         f'OR crisis OR protest OR resigns) after:{d0} before:{end}')
    try:
        feed = feedparser.parse(f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-GB&gl=GB&ceid=GB:en")
    except Exception:
        return {"count": 0, "items": []}
    items = []
    for e in feed.entries[:3]:
        src = e.get("source", {}).get("title", "") if isinstance(e.get("source"), dict) else ""
        items.append({"title": e.get("title", ""), "link": e.get("link", ""), "source": src})
    return {"count": len(feed.entries), "items": items}


def update_track(ideas: list[dict], ccy_px: dict, params: dict) -> dict:
    """Enregistre chaque nouvelle idée (score ≥ 45) et note les idées ouvertes à chaque passage."""
    try:
        tr = json.loads(TRACK.read_text(encoding="utf-8"))
    except Exception:
        tr = {}
    items = tr.get("ideas", [])
    known = {t["id"] for t in items}
    open_keys = {(t["ccy"], t["kind"]) for t in items if t.get("status") == "open"}
    for i in ideas:
        c, t = i["ccy"], i["trade"]
        if i["score"] < 45 or (c, i["kind"]) in open_keys or c not in ccy_px:
            continue
        d = ccy_px[c].index[-1].strftime("%Y-%m-%d")
        tid = f"{d}-{c}-{i['kind']}"
        if tid in known:
            continue
        items.append({"id": tid, "date": d, "created": NOW.isoformat(timespec="seconds"), "ccy": c, "kind": i["kind"],
                      "side": i["side"], "pair": i["pair"], "score": i["score"], "title": idea_title(i),
                      "entry": round(t["e"], 6), "stop": round(t["s"], 6), "target": round(t["tg"], 6),
                      "horizon": t["h"], "params": params, "status": "open"})
        open_keys.add((c, i["kind"]))
    for t in items:
        if t.get("status") != "open" or t["ccy"] not in ccy_px:
            continue
        s = ccy_px[t["ccy"]]
        hl = HL.get(t["ccy"], pd.DataFrame({"high": s, "low": s}))
        t.update(track.evaluate(t["side"], t["entry"], t["stop"], t["target"], pd.Timestamp(t["date"]), t["horizon"],
                                hl["high"], hl["low"], s))
        if t["status"] == "lost" and "news" not in t:
            t["news"] = news_check(t["ccy"], t["date"], t["exit_date"])
    items = items[-400:]
    closed = [t for t in items if t.get("status") in ("won", "lost", "expired")]
    out = {"generated_at": NOW.isoformat(timespec="seconds"), "params": params,
           "rules": "Entry at the close of the signal day; target hit first = won, stop hit first = lost, both on the "
                    "same day = lost, neither within the horizon = expired at the close. R = result / risk.",
           "summary": track.summary(items), "open": sum(t.get("status") == "open" for t in items),
           "breakdown": track.breakdown(closed), "ideas": items}
    TRACK.write_text(json.dumps(out, ensure_ascii=False, default=float), encoding="utf-8")
    log(f"track.json : {len(items)} idées suivies, {out['open']} ouvertes, bilan {out['summary']}")
    return out


# ─────────────────────────────── Rédaction ──────────────────────────────────

def cap(t: str) -> str:
    return t[:1].upper() + t[1:]


def sgn(x: float, d: int = 1, unit: str = "%") -> str:
    return f"{x:+.{d}f}{unit}".replace("-", "−")


def side_words(i: dict) -> str:
    c = i["ccy"]
    return f"long {c} (sell {i['pair']})" if i["side"] == "sell" else f"short {c} (buy {i['pair']})"


def idea_title(i: dict) -> str:
    n = NAMES[i["ccy"]]
    if i["kind"] == "divergence":
        w = DRIVER_WORD[i["driver"]]
        return f"The {n} forgot to check {w}" if i["side"] == "sell" else f"The {n} is running ahead of {w}"
    if i["big"]:
        return f"The {n} breaks a one-year {'low' if i['side'] == 'buy' else 'high'}"
    return f"The {n} breaks out of its three-month range"


def idea_story(i: dict, st: dict) -> str:
    n, c = NAMES[i["ccy"]], i["ccy"]
    if i["kind"] == "divergence":
        dv, w = i["div"], DRIVER_WORD[i["driver"]]
        return (f"Over the last 20 sessions {w} moved {sgn(dv['drv20'])}. Given the link of the past year, the {n} "
                f"should have moved about {sgn(dv['em20_implied'])} against the dollar. It moved {sgn(dv['em20'])}. "
                f"That gap is {abs(dv['z']):.1f} standard deviations wide, which is rare.")
    lvl = "one-year" if i["big"] else "three-month"
    way = "weakest" if i["side"] == "buy" else "strongest"
    return (f"The {n} is trading at its {way} level in a {lvl} window: {i['pair']} at {fmt_px(st['last'])}, "
            f"{sgn(st['em1w'])} on the week. Range breaks in EM FX tend to run for a few days, because stops "
            f"and option hedges sit just beyond the old range.")


def idea_short(i: dict, st: dict) -> str:
    if i["kind"] == "divergence":
        dv = i["div"]
        txt = (f"{cap(DRIVER_WORD[i['driver']])} {sgn(dv['drv20'])} over 20 sessions: the {i['ccy']} should be "
               f"{sgn(dv['em20_implied'])}, it is {sgn(dv['em20'])} ({abs(dv['z']):.1f} sd gap).")
    else:
        txt = f"{i['pair']} at {fmt_px(st['last'])}, {i['ccy']} {sgn(st['em1w'])} on the week."
    return f"{txt} Idea: {side_words(i)}, stop {i['trade']['stop']}, target {i['trade']['target']}."


def idea_block(i: dict, st: dict, cot: dict) -> dict:
    """Le « trade du jour » découpé comme un article Aktionnaire."""
    c, n, t = i["ccy"], NAMES[i["ccy"]], i["trade"]
    if i["kind"] == "divergence":
        dv, w = i["div"], DRIVER_WORD[i["driver"]]
        why = (f"The {n} usually follows {w} (correlation {dv['rho']:+.2f} over a year). When the two drift apart "
               f"this much, the gap tends to close: either {w} was wrong, or the currency was. Without news to "
               f"explain it, we bet on the currency catching up.")
        facts = [f"{cap(w)} over 20 sessions: {sgn(dv['drv20'])}",
                 f"{n} expected from that link: {sgn(dv['em20_implied'])}, actual: {sgn(dv['em20'])}",
                 f"Gap: {abs(dv['z']):.1f} standard deviations"]
        risk = (f"The gap can be real news that the model does not see (politics, intervention, a rating action). "
                + ("The trade also goes against the current trend. " if i["against_trend"] else ""))
        bottom = f"If {w} is right, the {n} has some catching up to do."
    else:
        why = (f"A clean break of a range often triggers stop-losses and option hedges just beyond it, which "
               f"feeds the move for a few sessions." + (" The 50-day average already sits on the right side of the "
                                                         "200-day, so the break goes with the trend." if i["aligned"] else ""))
        facts = [f"{i['pair']} at {fmt_px(st['last'])}, {'above' if i['side'] == 'buy' else 'below'} its "
                 f"3-month {'high' if i['side'] == 'buy' else 'low'} of {fmt_px(st['hi63'] if i['side'] == 'buy' else st['lo63'])}",
                 f"{n} over a week: {sgn(st['em1w'])}, over a month: {sgn(st['em1m'])}",
                 f"1-month realised vol: {st['vol1m']:.1f}% ({st['vol_pct']:.0f}th percentile of the year)"]
        if c in cot:
            facts.append(f"Speculators (CFTC): net {sgn(cot[c]['pct_oi'], 0)} of open interest, "
                         f"{cot[c]['rank']}th percentile over 3 years")
        risk = "False breaks are common in thin markets: if the pair closes back inside the range, the idea is wrong. "
        bottom = f"Momentum is on the side of {'the dollar' if i['side'] == 'buy' else 'the ' + n}, for now."
    if i.get("cb"):
        risk += f"{i['cb']['bank']} decides on {datetime.fromisoformat(i['cb']['date']).strftime('%a %d %b')}: binary risk, size down."
    trade = [f"Idea: {side_words(i)}",
             f"Entry {t['entry']} · stop {t['stop']} · target {t['target']} (risk/reward 1:{t['rr']})",
             f"Horizon: {t['horizon']} · stop distance {t['risk_pct']}% (one normal move over the horizon)"]
    return {"title": idea_title(i), "label": f"FX - {i['region']}", "why": why, "facts": facts, "trade": trade,
            "risk": risk.strip(), "bottom": bottom}


def headline(reg: dict, ideas: list[dict], stats: dict) -> str:
    if reg["state"] == "risk-off":
        return "Risk-off is back on the menu"
    if ideas and ideas[0]["score"] >= 60:
        return idea_title(ideas[0])
    mv = max(stats.items(), key=lambda kv: abs(kv[1]["em1d"]))
    if abs(mv[1]["z"]) >= 2:
        return f"Big day for the {NAMES[mv[0]]}"
    return "A quiet day in EM land"


def top_story(reg: dict, ideas: list[dict], stats: dict) -> str:
    worst = sorted(stats.items(), key=lambda kv: kv[1]["em1d"])
    if reg["state"] == "risk-off":
        hb = [f"{c} {sgn(stats[c]['em1d'])}" for c in HIGH_BETA if c in stats]
        parts = []
        if reg["vix"] is not None:
            parts.append(f"the VIX moved {sgn(reg['vix'], 0)}")
        if reg["dxy"] is not None:
            parts.append(f"the dollar index {sgn(reg['dxy'], 2)}")
        if reg["ust_bp"] is not None:
            parts.append(f"US 10-year yields {sgn(reg['ust_bp'], 0, ' bp')}")
        return (f"Risk-off is back: {', '.join(parts)} over the last session. High-beta EM currencies are the first "
                f"to pay in this kind of tape ({', '.join(hb[:4])}). Carry positions usually get cut first, so stops "
                f"stay tight today.")
    if ideas and ideas[0]["score"] >= 60:
        return idea_story(ideas[0], stats[ideas[0]["ccy"]]) + " Our trade of the day is below."
    c, st = max(stats.items(), key=lambda kv: abs(kv[1]["em1d"]))
    if abs(st["z"]) >= 2:
        return (f"The {NAMES[c]} moved {sgn(st['em1d'])} against the dollar, a {abs(st['z']):.1f}-sigma day. "
                f"That is the kind of move a PM will ask about before 8am, so here is the context.")
    quiet = min(stats.items(), key=lambda kv: kv[1]["vol_pct"])
    return (f"A quiet session for EM FX: no currency moved more than {abs(st['em1d']):.1f}% against the dollar. "
            f"Calm is information too: realised vol on the {NAMES[quiet[0]]} sits at the {quiet[1]['vol_pct']:.0f}th "
            f"percentile of its year, which makes options cheap for anyone who expects that to change.")


def markets_para(stats: dict, drv: dict, reg: dict, cur: dict) -> str:
    srt = sorted(stats.items(), key=lambda kv: -kv[1]["em1d"])
    best, worst = srt[0], srt[-1]
    regions = {}
    for c, st in stats.items():
        regions.setdefault(cur[c]["region"], []).append(st["em1d"])
    reg_txt = ", ".join(f"{REGION_LABEL.get(k, k)} {sgn(sum(v) / len(v), 2)}" for k, v in regions.items())

    def d(k, dec=1):
        s = drv.get(k)
        return sgn(pct(float(s.iloc[-1]), float(s.iloc[-2])), dec) if s is not None else "n/a"
    ust = f", US 10-year {sgn(reg['ust_bp'], 0, ' bp')}" if reg["ust_bp"] is not None else ""
    tone = {"risk-off": "The tone is clearly risk-off.", "risk-on": "Risk appetite is back.",
            "neutral": "No clear risk signal from the global factors."}[reg["state"]]
    return (f"The {NAMES[best[0]]} led EM FX ({sgn(best[1]['em1d'])}) while the {NAMES[worst[0]]} lagged "
            f"({sgn(worst[1]['em1d'])}). By region: {reg_txt}. On the macro side, the dollar index moved {d('DXY', 2)}"
            f"{ust}, Brent {d('Brent')}, copper {d('Copper')} and the S&P 500 {d('S&P 500')}. {tone}")


def doggy_bag(stats: dict, cot: dict) -> list[tuple[str, str]]:
    out = []
    c, st = max(stats.items(), key=lambda kv: abs(kv[1]["em1m"]))
    out.append(("The number", f"{sgn(st['em1m'])}. That is how much the {NAMES[c]} moved against the dollar "
                              f"over a month, the biggest move in our universe of {len(stats)} EM currencies."))
    if cot:
        c2 = max(cot, key=lambda k: abs(cot[k]["rank"] - 50))
        p = cot[c2]
        if p["rank"] >= 85:
            crowd = f"crowded long {c2}" if p["pct_oi"] > 0 else f"shorts in {c2} at their lightest in three years"
        elif p["rank"] <= 15:
            crowd = f"crowded short {c2}" if p["pct_oi"] < 0 else f"longs in {c2} at their lightest in three years"
        else:
            crowd = "not extreme"
        out.append(("The positioning", f"Speculators hold a net {sgn(p['pct_oi'], 0)} of open interest in {c2} "
                                       f"futures (CFTC, {p['date']}), the {p['rank']}th percentile over three years: "
                                       f"{crowd}." + (" Crowded trades unwind fast when the news turns." if crowd.startswith("crowded") else "")))
    c3, st3 = max(stats.items(), key=lambda kv: kv[1]["vol_pct"])
    out.append(("The vol check", f"The {NAMES[c3]} has its most nervous month of the year: realised vol at "
                                 f"{st3['vol1m']:.1f}%, " + ("the highest reading of the year." if st3["vol_pct"] >= 99 else f"{st3['vol_pct']:.0f}th percentile.")))
    return out


# ─────────────────────────────── HTML (e-mail) ──────────────────────────────

FONT = "-apple-system,BlinkMacSystemFont,'Helvetica Neue',Helvetica,Arial,sans-serif"
P = f"margin:0 0 18px;font-family:{FONT};font-size:16px;line-height:1.65;color:#222"
H2 = f"margin:8px 0 16px;font-family:{FONT};font-size:24px;line-height:1.25;color:#000;font-weight:800"
HR = '<hr style="border:0;border-top:2px solid #ececec;margin:26px 12px">'
e = html.escape


def pc(x: float, d: int = 1) -> str:
    col = "#1a8a55" if x > 0 else "#c0392b" if x < 0 else "#555"
    return f'<span style="color:{col}">{e(sgn(x, d))}</span>'


def render(issue: dict) -> str:
    s, st = issue, issue["stats"]
    rows = "".join(
        f'<tr><td style="padding:5px 8px;border-bottom:1px solid #eee"><b>{c}</b> <span style="color:#888">{e(NAMES[c])}</span></td>'
        f'<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right">{fmt_px(v["last"])}</td>'
        f'<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right">{pc(v["em1d"], 2)}</td>'
        f'<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right">{pc(v["em1w"])}</td>'
        f'<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right">{pc(v["em1m"])}</td></tr>'
        for c, v in sorted(st.items(), key=lambda kv: -kv[1]["em1d"]))
    drows = "".join(
        f'<tr><td style="padding:4px 8px;border-bottom:1px solid #eee">{e(k)}</td>'
        f'<td style="padding:4px 8px;border-bottom:1px solid #eee;text-align:right">{v["last"]}</td>'
        f'<td style="padding:4px 8px;border-bottom:1px solid #eee;text-align:right">{v["chg"]}</td></tr>'
        for k, v in s["drivers"].items())
    th = f'style="padding:6px 8px;text-align:right;font-size:12px;color:#666;border-bottom:2px solid #ddd"'
    table = (f'<table cellspacing="0" cellpadding="0" style="width:100%;border-collapse:collapse;font-family:{FONT};font-size:14px;color:#222">'
             f'<tr><th style="padding:6px 8px;text-align:left;font-size:12px;color:#666;border-bottom:2px solid #ddd">Currency</th>'
             f'<th {th}>USD/CCY</th><th {th}>1D*</th><th {th}>1W*</th><th {th}>1M*</th></tr>{rows}</table>')
    dtable = (f'<table cellspacing="0" cellpadding="0" style="width:100%;border-collapse:collapse;font-family:{FONT};font-size:14px;color:#222;margin-top:14px">'
              f'<tr><th style="padding:6px 8px;text-align:left;font-size:12px;color:#666;border-bottom:2px solid #ddd">Global factor</th>'
              f'<th {th}>Last</th><th {th}>1D</th></tr>{drows}</table>')
    t = s.get("trade")
    trade_html = ""
    if t:
        trade_html = (f'{HR}<div style="font-family:{FONT};font-size:15px;color:#1c3a63;margin:0 0 6px">{e(t["label"])}</div>'
                      f'<h2 style="{H2}">Trade of the day: {e(t["title"])}</h2>'
                      f'<p style="{P}"><b>Why it matters?</b> {e(t["why"])}</p>'
                      f'<p style="{P}"><b>In practice:</b></p><ul style="margin:0 0 18px;padding-left:24px">'
                      + "".join(f'<li style="{P};margin-bottom:6px">{e(x)}</li>' for x in t["facts"]) + "</ul>"
                      f'<div style="background:#f3f5f8;border-left:4px solid #1c3a63;padding:12px 16px;margin:0 0 18px">'
                      + "".join(f'<div style="font-family:{FONT};font-size:15px;line-height:1.7;color:#111">{"<b>" if k == 0 else ""}{e(x)}{"</b>" if k == 0 else ""}</div>'
                                for k, x in enumerate(t["trade"])) + "</div>"
                      f'<p style="{P}"><b>The risk:</b> {e(t["risk"])}</p>'
                      f'<p style="{P}"><b>Bottom line.</b> {e(t["bottom"])}</p>'
                      f'<p style="{P};font-style:italic">- Maurice</p>')
    radar = ""
    if s["radar"]:
        radar = (f'{HR}<h2 style="{H2}">Also on the radar</h2>'
                 + "".join(f'<p style="{P}">{x["emoji"]} <b>{e(x["title"])}:</b> {e(x["text"])}</p>' for x in s["radar"]))
    horizon = ""
    if s["horizon"]:
        def ev(x):
            dd = datetime.fromisoformat(x["date"]).strftime("%a %d %b")
            if x["kind"] == "holiday":
                return f'🏖️ <b>{dd} · {e(x["ccy"])} holiday:</b> {e(x["what"])}. {e(x.get("impact", ""))}.'
            emo = "🏦" if x["kind"] == "cb" else "📊"
            return f'{emo} <b>{dd} · {e(x["what"])}</b> ({e(x["ccy"])}): {"rate decision" if x["kind"] == "cb" else "data release"}.'
        horizon = f'{HR}<h2 style="{H2}">On the horizon this week</h2>' + "".join(f'<p style="{P}">{ev(x)}</p>' for x in s["horizon"][:8])
    bag = f'{HR}<h2 style="{H2}">The EM Desk Bag</h2>' + "".join(f'<p style="{P}"><b>{e(k)}:</b> {e(v)}</p>' for k, v in s["bag"])
    news = ""
    if s["news"]:
        news = (f'{HR}<h2 style="{H2}">And apart from that…</h2><ul style="margin:0 0 10px;padding-left:24px">'
                + "".join(f'<li style="{P};margin-bottom:10px"><b>{e(n["ccy"])}</b> · <a href="{e(n["link"])}" style="color:#000;font-weight:700">{e(n["title"])}</a>'
                          f'{" <span style=color:#888>(" + e(n["source"]) + ")</span>" if n["source"] else ""}</li>' for n in s["news"]) + "</ul>")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(s['subject'])}</title></head>
<body style="margin:0;background:#f3f3f3"><div style="max-width:680px;margin:0 auto;background:#fff;padding:26px 24px">
<div style="font-family:{FONT};font-size:12px;letter-spacing:.08em;color:#1c3a63;font-weight:700;text-transform:uppercase;margin-bottom:18px">EM Daily · {e(s['date_long'])}</div>
<h1 style="margin:0 0 18px;font-family:{FONT};font-size:30px;color:#000;font-weight:800">Good morning.</h1>
<p style="{P}">{e(s['story'])}</p>
<p style="{P};font-style:italic">- Maurice</p>
{HR}<h2 style="{H2}">On the markets, last 24 hours</h2>
{table}{dtable}
<p style="margin:10px 0 18px;font-family:{FONT};font-size:13px;color:#999;font-style:italic">*Change of the EM currency against the dollar: + means the currency strengthened. Delayed public data, {e(s['asof'])}.</p>
<p style="{P}"><b>Markets:</b> {e(s['markets'])}</p>
{trade_html}{radar}{horizon}{bag}{news}
{HR}<p style="margin:0 0 8px;font-family:{FONT};font-size:13px;color:#888;line-height:1.6">Signals come from rules applied to free, delayed public data (Yahoo Finance, CFTC, Google News). Educational project, not investment advice.
<br><a href="{e(SITE)}" style="color:#1c3a63;font-weight:700">Open the EM Desk</a></p>
</div></body></html>"""


def render_alert(alerts: list[dict]) -> str:
    items = "".join(
        f'<div style="border-left:4px solid {"#c0392b" if a["severity"] == "high" else "#1c3a63"};padding:10px 14px;margin:0 0 14px;background:#fafafa">'
        f'<div style="font-family:{FONT};font-size:17px;font-weight:800;color:#000">{a["emoji"]} {e(a["title"])}</div>'
        f'<div style="font-family:{FONT};font-size:15px;line-height:1.6;color:#222;margin-top:4px">{e(a["text"])}</div>'
        + ("".join(f'<div style="font-family:{FONT};font-size:14px;color:#111;margin-top:2px">{e(x)}</div>' for x in a.get("trade", [])))
        + "</div>" for a in alerts)
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="margin:0;background:#f3f3f3">'
            f'<div style="max-width:640px;margin:0 auto;background:#fff;padding:22px">'
            f'<div style="font-family:{FONT};font-size:12px;letter-spacing:.08em;color:#c0392b;font-weight:700;text-transform:uppercase;margin-bottom:12px">EM Desk alert · {NOW_LON:%d %b %H:%M} London</div>'
            f'{items}<p style="font-family:{FONT};font-size:12px;color:#888">Rule-based signal on delayed public data. Not investment advice. '
            f'<a href="{e(SITE)}" style="color:#1c3a63">Open the EM Desk</a></p></div></body></html>')


def send_mail(subject: str, body_html: str) -> bool:
    user, pwd = os.environ.get("GMAIL_USER", "").strip(), os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
    to = [x.strip() for x in (os.environ.get("NEWSLETTER_TO") or user).split(",") if x.strip()]
    if not (user and pwd and to):
        log("e-mail non configuré (secrets GMAIL_USER / GMAIL_APP_PASSWORD absents) : envoi sauté")
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, f"EM Daily <{user}>", ", ".join(to)
    msg.attach(MIMEText("Open this e-mail in HTML, or read it on " + SITE, "plain", "utf-8"))
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as s:
            s.login(user, pwd)
            s.sendmail(user, to, msg.as_string())
        log(f"e-mail envoyé : {subject}")
        return True
    except Exception as ex:
        log("e-mail en échec :", type(ex).__name__, ex)
        return False


# ─────────────────────────────── Alertes ────────────────────────────────────

def build_alerts(ideas, reg, stats, cot, flags) -> list[dict]:
    day = TODAY.isoformat()
    out = []
    if reg["state"] == "risk-off":
        out.append({"id": f"{day}-GLOBAL-riskoff", "ccy": "GLOBAL", "kind": "regime", "severity": "high", "emoji": "🚨",
                    "title": "Risk-off signal",
                    "text": f"VIX {sgn(reg['vix'] or 0, 0)}, DXY {sgn(reg['dxy'] or 0, 2)}, UST 10Y "
                            f"{sgn(reg['ust_bp'] or 0, 0, ' bp')}, S&P 500 {sgn(reg['spx'] or 0)}. High-beta EM FX "
                            f"({', '.join(HIGH_BETA)}) is the most exposed."})
    for i in ideas:
        if i["score"] < 45:
            continue
        st = stats[i["ccy"]]
        out.append({"id": f"{day}-{i['ccy']}-{i['kind']}-{i['side']}", "ccy": i["ccy"], "kind": i["kind"],
                    "severity": "high" if i["score"] >= 60 else "medium", "emoji": "💡" if i["score"] >= 60 else "👀",
                    "title": idea_title(i), "text": idea_story(i, st), "short": idea_short(i, st), "score": i["score"],
                    "trade": [f"Idea: {side_words(i)}",
                              f"Entry {i['trade']['entry']} · stop {i['trade']['stop']} · target {i['trade']['target']}"]})
    for c, st in stats.items():
        if abs(st["z"]) >= 2.5 and not flags.get(c):
            out.append({"id": f"{day}-{c}-move", "ccy": c, "kind": "move", "severity": "high" if abs(st["z"]) >= 3 else "medium",
                        "emoji": "⚡", "title": f"{c}: {abs(st['z']):.1f}-sigma move",
                        "text": f"The {NAMES[c]} moved {sgn(st['em1d'])} against the dollar today ({st['date']})."})
    for c, p in cot.items():
        if p["rank"] >= 90 or p["rank"] <= 10:
            out.append({"id": f"{p['date']}-{c}-cot", "ccy": c, "kind": "positioning", "severity": "medium", "emoji": "🧲",
                        "title": f"{c}: speculative positioning at an extreme",
                        "text": f"Net {sgn(p['pct_oi'], 0)} of open interest, {p['rank']}th percentile over 3 years "
                                f"(CFTC, {p['date']}). " + ("Crowded: risk of a sharp unwind if the news turns."
                                if (p["rank"] >= 90) == (p["pct_oi"] > 0) else
                                "Positioning is already light, so there is room to add if the story improves.")})
    return out


# ─────────────────────────────── Main ───────────────────────────────────────

def main():
    seed = json.loads((ROOT / "data" / "em_desk.json").read_text(encoding="utf-8"))
    cur = seed["currencies"]
    try:
        prev = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    state = prev.get("state", {})
    try:
        em = json.loads((ROOT / "em.json").read_text(encoding="utf-8"))
    except Exception:
        em = {}
    try:
        events = json.loads((ROOT / "data" / "em_events.json").read_text(encoding="utf-8"))["events"]
    except Exception:
        events = []
    flags = {r["ccy"]: bool(r.get("unconfirmed")) for r in (em.get("market") or {}).get("fx", [])}

    ccy_px, drv = load_prices(seed)
    if len(ccy_px) < 8:
        log("pas assez de devises : on garde la version précédente")
        return
    stats = {}
    for c, s in ccy_px.items():
        try:
            stats[c] = ccy_stats(s)
        except Exception as ex:
            log("stats", c, ex)
    divs = {}
    for c, s in ccy_px.items():
        k = CCY_DRIVER.get(c)
        if k in drv:
            try:
                dv = divergence(s, drv[k])
                if dv:
                    divs[c] = dv
            except Exception as ex:
                log("divergence", c, ex)
    reg = regime(drv)
    try:
        cot = load_cot()
    except Exception as ex:
        log("COT indisponible :", ex)
        cot = prev.get("cot", {})
    horizon = upcoming(events, em.get("holidays", []))
    fx_check = fx_official_check(ccy_px)
    for c, r in fx_check.items():
        if r.get("status") == "check":
            flags[c] = True               # écart avec la source officielle : pas d'idée ni d'alerte sur cette devise
    params = load_params()
    ideas = build_ideas(stats, divs, reg, cot, cur, horizon, flags, params)
    try:
        update_track(ideas, ccy_px, params)
    except Exception as ex:
        log("suivi des idées en échec :", type(ex).__name__, ex)
    alerts = build_alerts(ideas, reg, stats, cot, flags)

    # ── Alertes : envoi des NOUVEAUX signaux forts (une fois par signal, plafond quotidien) ──
    sent = state.get("sent", [])
    mails = state.get("alert_mails", {})
    new = [a for a in alerts if a["id"] not in sent]
    weekday = NOW_LON.weekday() < 5
    to_mail = [a for a in new if a["severity"] == "high"]
    if to_mail and weekday and mails.get(TODAY.isoformat(), 0) < MAX_ALERT_MAILS:
        subj = f"🚨 EM alert: {to_mail[0]['title']}" + (f" (+{len(to_mail) - 1})" if len(to_mail) > 1 else "")
        if send_mail(subj, render_alert(to_mail)):
            mails[TODAY.isoformat()] = mails.get(TODAY.isoformat(), 0) + 1
    sent = (sent + [a["id"] for a in new])[-300:]
    history = (new + prev.get("alerts", []))
    for a in new:
        a["ts"] = NOW.isoformat(timespec="seconds")
    history = [a for a in history if a.get("ts")][:60]

    # ── Newsletter : une fois par jour ouvré, à partir de 06:30 Londres ──
    issues = prev.get("issues", {})
    due = weekday and (NOW_LON.hour, NOW_LON.minute) >= SEND_AT and state.get("last_issue") != TODAY.isoformat()
    if due or FORCE or not issues:
        top = ideas[0] if ideas and ideas[0]["score"] >= 45 else None
        drv_tbl = {}
        for k in ["DXY", "UST 10Y", "VIX", "S&P 500", "Brent", "Copper", "Gold", "EM equities (EEM)", "EM sovereign debt (EMB)"]:
            s = drv.get(k)
            if s is None:
                continue
            last, p0 = float(s.iloc[-1]), float(s.iloc[-2])
            drv_tbl[k] = {"last": f"{last:.2f}%" if k == "UST 10Y" else f"{last:,.2f}",
                          "chg": sgn((last - p0) * 100, 0, " bp") if k == "UST 10Y" else sgn(pct(last, p0))}
        radar = []
        for a in alerts:
            if top and a["ccy"] == top["ccy"] and a["kind"] == top["kind"]:
                continue
            radar.append({"emoji": a["emoji"], "title": a["title"], "text": a.get("short") or a["text"]})
        news_ccys = ([top["ccy"]] if top else []) + [c for c, _ in sorted(stats.items(), key=lambda kv: -abs(kv[1]["z"]))]
        try:
            news = load_news(list(dict.fromkeys(news_ccys)))
        except Exception as ex:
            log("news", ex)
            news = []
        issue = {"date": TODAY.isoformat(), "date_long": NOW_LON.strftime("%A %d %B %Y"),
                 "asof": f"{NOW_LON:%d %b %H:%M} London",
                 "subject": "🌍 " + headline(reg, ideas, stats), "story": top_story(reg, ideas, stats),
                 "stats": stats, "drivers": drv_tbl, "markets": markets_para(stats, drv, reg, cur),
                 "trade": idea_block(top, stats[top["ccy"]], cot) if top else None,
                 "radar": radar[:5], "horizon": horizon, "bag": doggy_bag(stats, cot), "news": news}
        page = render(issue)
        issues[TODAY.isoformat()] = {"subject": issue["subject"], "html": page}
        issues = dict(sorted(issues.items())[-10:])
        if due or FORCE:
            if send_mail(issue["subject"], page) or not os.environ.get("GMAIL_USER"):
                state["last_issue"] = TODAY.isoformat()
        log("newsletter :", issue["subject"])

    def slim(i):
        return {k: v for k, v in i.items() if k not in ("div",)} | (
            {"div": {k: round(v, 2) for k, v in i["div"].items()}} if i.get("div") else {})
    state.update({"sent": sent, "alert_mails": dict(sorted(mails.items())[-7:])})
    out = {"generated_at": NOW.isoformat(timespec="seconds"), "regime": reg,
           "ideas": [slim(i) | {"title": idea_title(i), "text": idea_story(i, stats[i["ccy"]]),
                                 "short": idea_short(i, stats[i["ccy"]])} for i in ideas],
           "alerts": history, "cot": cot, "fx_check": fx_check, "params": params,
           "signals": {c: {"z": round(st["z"], 2), "em1d": round(st["em1d"], 2), "em1w": round(st["em1w"], 2),
                           "em1m": round(st["em1m"], 2), "vol_pct": round(st["vol_pct"]),
                           "div_z": round(divs[c]["z"], 2) if c in divs else None,
                           "driver": CCY_DRIVER.get(c),
                           "range": "3M high" if st["last"] > st["hi63"] else "3M low" if st["last"] < st["lo63"] else ""}
                       for c, st in stats.items()},
           "issues": issues, "state": state}
    OUT.write_text(json.dumps(out, ensure_ascii=False, default=float), encoding="utf-8")
    log(f"daily.json : {len(ideas)} idées, {len(alerts)} signaux ({len(new)} nouveaux), régime {reg['state']}")


if __name__ == "__main__":
    main()
