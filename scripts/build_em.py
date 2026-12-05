"""
build_em.py — onglet Millennium (EM Desk) : écrit em.json.

Deux parties :
1. DESK (données fictives, data/em_desk.json) — analyse des notes de réunion avec les PMs :
   - chaque phrase est classée par catégorie (onboarding, liquidité, crédit, ops...) avec des règles simples,
   - on repère les problèmes qui reviennent (même devise / même banque, plusieurs PMs, sur 30 jours),
   - on propose une action : meilleures banques du scorecard pour la devise, ou la procédure à suivre.
   Tout est fait par règles, sans IA externe : les notes ne quittent jamais la machine.
2. MARCHÉ (données réelles) — devises EM : mouvement du jour vs historique (z-score), volatilité,
   niveau d'alerte, et jours fériés locaux à venir (fixings NDF, dates de valeur).
   Ce sont des observations, pas des recommandations de trading.
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "em_desk.json"
OUT = ROOT / "em.json"
NOW = datetime.now(timezone.utc)
TODAY = NOW.date()


# ─────────────────────────── 1. DESK : notes de réunion ───────────────────────────
def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def analyse_note(note: dict, rules: dict, ccys: list[str], banks: list[str]) -> dict:
    """Découpe une note en problèmes (une phrase = un problème potentiel) et en action."""
    issues, action = [], None
    for s in split_sentences(note["text"]):
        if s.upper().startswith("ACTION:"):
            action = s.split(":", 1)[1].strip()
            continue
        low = s.lower()
        cats = [c for c, kws in rules["categories"].items() if any(k in low for k in kws)]
        if not cats:
            continue
        found_ccy = [c for c in ccys if re.search(rf"\b(USD)?{c}\b", s)]
        found_bank = [b for b in banks if b in s]
        issues.append({"text": s, "cats": cats, "ccys": found_ccy, "banks": found_bank})
    return {**note, "issues": issues, "action": action}


def recurring_issues(notes: list[dict], rules: dict) -> list[dict]:
    """Regroupe les problèmes par (catégorie, devise, banque) et garde ceux qui reviennent."""
    rec = rules["recurring"]
    last = max(date.fromisoformat(n["date"]) for n in notes)
    start = last - timedelta(days=rec["window_days"])
    groups: dict[tuple, dict] = defaultdict(lambda: {"mentions": 0, "pms": set(), "notes": [], "last": ""})
    for n in notes:
        if date.fromisoformat(n["date"]) < start:
            continue
        for it in n["issues"]:
            for cat in it["cats"]:
                keys = set()   # clé précise (devise + banque) et clés partielles (devise seule, banque seule)
                for c in it["ccys"] or [None]:
                    for b in it["banks"] or [None]:
                        keys |= {(cat, c, b), (cat, c, None), (cat, None, b)}
                for k in keys:
                    if k[1] is None and k[2] is None:
                        continue  # trop vague pour être utile
                    g = groups[k]
                    g["mentions"] += 1
                    g["pms"].add(n["pm"])
                    if n["id"] not in g["notes"]:
                        g["notes"].append(n["id"])
                    g["last"] = max(g["last"], n["date"])
    out = []
    for (cat, ccy, bank), g in groups.items():
        recurring = g["mentions"] >= rec["min_mentions"] or (len(g["pms"]) >= rec["min_pms"] and g["mentions"] >= 2)
        if recurring or g["mentions"] >= 2:   # 2 mentions par le même PM = problème émergent, à surveiller
            out.append({"cat": cat, "ccy": ccy, "bank": bank, "mentions": g["mentions"],
                        "level": "recurring" if recurring else "emerging",
                        "pms": sorted(g["pms"]), "notes": g["notes"], "last": g["last"]})
    # On retire un groupe s'il est inclus dans un groupe plus précis avec les mêmes mentions
    out.sort(key=lambda x: (-(x["ccy"] is not None) - (x["bank"] is not None), -x["mentions"]))
    kept = []
    for x in out:
        if any(k["cat"] == x["cat"] and k["mentions"] >= x["mentions"]
               and (x["ccy"] in (None, k["ccy"])) and (x["bank"] in (None, k["bank"])) for k in kept):
            continue
        kept.append(x)
    kept.sort(key=lambda x: (x["level"] != "recurring", -x["mentions"], -len(x["pms"])))
    return kept


def bank_scores(scorecard: list[dict]) -> dict:
    """Note composite 0–100 par (banque, devise) : prix 40 %, profondeur 30 %, spread 30 %."""
    by_ccy = defaultdict(list)
    for r in scorecard:
        by_ccy[r["ccy"]].append(r)
    out = {}
    for ccy, rows in by_ccy.items():
        spreads = [r["spread_bps"] for r in rows]
        lo, hi = min(spreads), max(spreads)
        for r in rows:
            spread_score = 1 - (r["spread_bps"] - lo) / (hi - lo) if hi > lo else 1
            s = 0.4 * (r["pricing"] - 1) / 4 + 0.3 * (r["depth"] - 1) / 4 + 0.3 * spread_score
            if not r["products"]:
                s = 0  # pas encore live
            out[(r["bank"], ccy)] = round(100 * s)
    return out


def suggest(issue: dict, scores: dict, seed: dict, procedures: list[dict]) -> dict:
    """Propose une action concrète pour un problème récurrent."""
    cat, ccy, bank = issue["cat"], issue["ccy"], issue["bank"]
    proc = next((p for p in procedures if cat in p["cats"]), None)
    if cat == "Onboarding" and bank:   # une banque précise : procédure « nouvelle contrepartie »
        proc = next((p for p in procedures if p["id"] == "p-onb-bank"), proc)
    text = ""
    alt = []
    if cat in ("Liquidity & pricing", "Credit lines", "Product access") and ccy:
        alt = sorted(((b, s) for (b, c), s in scores.items() if c == ccy and b != bank and s > 0),
                     key=lambda x: -x[1])[:3]
        names = ", ".join(f"{b} ({s})" for b, s in alt)
        if cat == "Liquidity & pricing":
            text = f"Route {ccy} flow to the best scored banks: {names}."
            if bank:
                text += f" Review {bank}'s {ccy} performance with its relationship manager."
        elif cat == "Credit lines":
            text = f"Ask for a line increase{' with ' + bank if bank else ''}; meanwhile use {names}."
        else:
            text = f"Banks already covering {ccy}: {names}."
    elif cat == "Financing & balance sheet":
        best = sorted(seed["repo_capacity"].items(), key=lambda x: -x[1])[:3]
        text = "Banks with the most repo capacity: " + ", ".join(f"{b} ({v}/5)" for b, v in best) + "."
    elif proc:
        text = f"Follow the procedure: {proc['title']}."
    return {"text": text, "procedure": proc["id"] if proc else None, "alternatives": [b for b, _ in alt]}


def build_desk(seed: dict) -> dict:
    ccys, banks, rules = list(seed["currencies"]), seed["banks"], seed["rules"]
    notes = [analyse_note(n, rules, ccys, banks) for n in seed["notes"]]
    scores = bank_scores(seed["scorecard"])
    rec = recurring_issues(notes, rules)
    for r in rec:
        r["suggestion"] = suggest(r, scores, seed, seed["procedures"])
    actions = [{"note": n["id"], "date": n["date"], "pm": n["pm"], "text": n["action"], "status": n.get("action_status", "open")}
               for n in notes if n["action"]]
    cat_count = defaultdict(int)
    for n in notes:
        for it in n["issues"]:
            for c in it["cats"]:
                cat_count[c] += 1
    return {
        "notes": notes,
        "recurring": rec,
        "actions": actions,
        "by_category": dict(sorted(cat_count.items(), key=lambda x: -x[1])),
        "scores": [{"bank": b, "ccy": c, "score": s} for (b, c), s in scores.items()],
        "scorecard": seed["scorecard"],
        "repo_capacity": seed["repo_capacity"],
        "procedures": seed["procedures"],
        "rules": rules,
        "banks": banks,
    }


# ─────────────────────────── 2. MARCHÉ : devises EM (données réelles) ───────────────────────────
def build_market(currencies: dict, previous: dict) -> dict:
    try:
        import yfinance as yf
        tickers = [m["yahoo"] for m in currencies.values()]
        data = yf.download(tickers, period="1y", interval="1d", group_by="ticker", progress=False, threads=True)
    except Exception as e:  # pas de réseau : on garde l'ancienne version
        print("market: download failed", e)
        return previous.get("market", {})
    rows = []
    for ccy, m in currencies.items():
        try:
            try:
                px = data[m["yahoo"]]["Close"].dropna()
            except Exception:
                px = []
            for alt in m.get("yahoo_alt", []) if len(px) < 60 else []:   # ticker de secours (ex. CNH)
                try:
                    px = yf.download(alt, period="1y", interval="1d", progress=False)["Close"].squeeze().dropna()
                except Exception:
                    continue
                if len(px) >= 60:
                    break
            if len(px) < 60:
                raise ValueError("too little history")
            rets = px.pct_change().dropna()
            last_ret = float(rets.iloc[-1])
            hist = rets.iloc[:-1]
            sd = float(hist.std())
            z = last_ret / sd if sd else 0.0
            vol1m = float(rets.iloc[-21:].std() * math.sqrt(252) * 100)
            # percentile de la vol 1 mois par rapport aux vols 1 mois de l'année
            roll = (rets.rolling(21).std() * math.sqrt(252) * 100).dropna()
            vol_pct = float((roll <= vol1m).mean() * 100)
            chg1m = float((px.iloc[-1] / px.iloc[-22] - 1) * 100)
            level = "high" if abs(z) >= 2 or vol_pct >= 90 else "watch" if abs(z) >= 1.5 or vol_pct >= 75 else "normal"
            rows.append({"ccy": ccy, "pair": "USD" + ccy, "last": round(float(px.iloc[-1]), 4),
                         "chg1d": round(last_ret * 100, 2), "z": round(z, 2), "chg1m": round(chg1m, 2),
                         "vol1m": round(vol1m, 1), "vol_pct": round(vol_pct), "level": level,
                         "date": px.index[-1].strftime("%Y-%m-%d"),
                         "spark": [round(float(v), 4) for v in px.iloc[-60:].tolist()]})
        except Exception as e:
            print("market:", ccy, e)
    # Contrôle qualité : un gros mouvement doit être confirmé par un 2e ticker Yahoo (ex. USDIDR=X),
    # sinon on le marque « à vérifier » (Yahoo a parfois des points aberrants sur les devises NDF).
    for r in rows:
        if abs(r["z"]) < 2:
            continue
        r["unconfirmed"] = None
        try:
            alt = yf.download(f"USD{r['ccy']}=X", period="1mo", interval="1d", progress=False)["Close"].squeeze().dropna()
            if len(alt) >= 2:
                alt_ret = float(alt.iloc[-1] / alt.iloc[-2] - 1) * 100
                r["unconfirmed"] = abs(alt_ret - r["chg1d"]) > max(0.5, abs(r["chg1d"]) / 2)
        except Exception as e:
            print("check:", r["ccy"], e)
    if not rows:
        return previous.get("market", {})
    return {"generated_at": NOW.isoformat(timespec="seconds"), "source": "Yahoo Finance (delayed)", "fx": rows,
            "insights": insights(rows)}


def insights(rows: list[dict]) -> list[str]:
    """Observations factuelles, rédigées automatiquement (pas de recommandation de trade)."""
    out = []
    big = sorted((r for r in rows if not r.get("unconfirmed")), key=lambda r: -abs(r["z"]))[:2]
    for r in big:
        if abs(r["z"]) >= 1.5:
            way = "weakened" if r["chg1d"] > 0 else "strengthened"
            out.append(f"{r['ccy']} {way} {abs(r['chg1d']):.2f}% vs USD today, a {abs(r['z']):.1f}-sigma move vs its 1-year history.")
    hv = [r for r in rows if r["vol_pct"] >= 85]
    flagged = [r["ccy"] for r in rows if r.get("unconfirmed")]
    if flagged:
        out.append("Large move not confirmed by a second source for " + ", ".join(flagged) + ": possible data error, check before using.")
    if hv:
        out.append("1-month volatility in the top 15% of the past year for: " + ", ".join(r["ccy"] for r in hv) + ". Expect wider spreads.")
    trend = sorted(rows, key=lambda r: -abs(r["chg1m"]))[0]
    way = "lost" if trend["chg1m"] > 0 else "gained"
    out.append(f"Largest 1-month move: {trend['ccy']} {way} {abs(trend['chg1m']):.1f}% vs USD.")
    calm = [r["ccy"] for r in rows if r["level"] == "normal"]
    if calm:
        out.append(f"{len(calm)} of {len(rows)} EM currencies trade in a normal regime today.")
    return out


def build_holidays(currencies: dict, days: int = 21) -> list[dict]:
    """Jours fériés locaux à venir : ils décalent les fixings NDF et les dates de valeur."""
    try:
        import holidays as hol
    except Exception as e:
        print("holidays: library missing", e)
        return []
    end = TODAY + timedelta(days=days)
    out = []
    years = sorted({TODAY.year, end.year})
    sources = {ccy: m["country"] for ccy, m in currencies.items()}
    sources["USD"] = "US"
    for ccy, ctry in sources.items():
        try:
            cal = hol.country_holidays(ctry, years=years)
        except Exception:
            continue
        for d, name in sorted(cal.items()):
            if TODAY <= d <= end and d.weekday() < 5:
                m = currencies.get(ccy, {})
                impact = ("Moves the NDF fixing and the value date" if m.get("delivery") == "NDF"
                          else "USD settlement closed: value dates move for every USD pair" if ccy == "USD"
                          else "Local market closed: value date moves")
                out.append({"date": d.isoformat(), "ccy": ccy, "country": ctry, "name": name, "impact": impact})
    out.sort(key=lambda x: (x["date"], x["ccy"]))
    return out


def main():
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    try:
        previous = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        previous = {}
    payload = {
        "generated_at": NOW.isoformat(timespec="seconds"),
        "disclaimer": "Personal project, not affiliated with Millennium. Desk data (notes, banks, scores, procedures) is fictional. Market data is real but delayed.",
        "currencies": seed["currencies"],
        "desk": build_desk(seed),
        "market": build_market(seed["currencies"], previous),
        "holidays": build_holidays(seed["currencies"]),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    d = payload["desk"]
    print(f"em.json: {len(d['notes'])} notes, {len(d['recurring'])} recurring issues, "
          f"{len(payload['market'].get('fx', []))} EM currencies, {len(payload['holidays'])} holidays")


if __name__ == "__main__":
    main()
