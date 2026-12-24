"""Backtest et calibrage des idées de trade EM (une fois par jour) → backtest.json.

1. Rejoue les règles d'EM Daily (divergence devise / facteur, cassure de range) jour par jour sur ~2 ans,
   avec seulement les données connues à chaque date (pas de regard vers le futur).
2. Note chaque idée avec les mêmes règles que le suivi en direct (scripts/track.py).
3. Calibrage « walk-forward » : 18 jeux de réglages (seuil de divergence, taille du stop, horizon) sont comparés
   sur la première moitié de la période ; le meilleur n'est adopté que s'il bat aussi les réglages par défaut
   sur la seconde moitié, qu'il n'a pas servi à choisir. C'est la protection contre le surapprentissage.

Simplifications assumées : pas de régime de risque, de positionnement CFTC ni de banques centrales dans le score
(ces données ne sont pas disponibles en historique gratuit), données quotidiennes, pas de coûts de transaction.
"""
from __future__ import annotations

import itertools
import json
import math
import os
import sys
import time

import numpy as np
import pandas as pd

import build_daily as bd
import track

OUT = bd.ROOT / "backtest.json"
FORCE = os.environ.get("BACKTEST_FORCE", "").lower() in ("1", "true", "yes")
GRID = {"div_z": [1.5, 2.0, 2.5], "k": [0.8, 1.0, 1.3], "h": [10, 15]}
NEUTRAL = {"state": "neutral"}


def load(seed: dict):
    if bd.FAKE:
        rng = np.random.default_rng(11)
        idx = pd.bdate_range(end=bd.TODAY, periods=800)
        drv = {k: pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))), index=idx) for k in bd.DRIVERS}
        ccy = {}
        for c in seed["currencies"]:
            dr = np.log(drv[bd.CCY_DRIVER.get(c, "DXY")]).diff().fillna(0).values
            r = -0.4 * dr + rng.normal(0, 0.004, len(idx))
            ccy[c] = pd.Series(5 * np.exp(np.cumsum(r)), index=idx)
            bd.HL[c] = pd.DataFrame({"high": ccy[c] * 1.003, "low": ccy[c] * 0.997})
        return ccy, drv
    import yfinance as yf
    cur = seed["currencies"]
    tickers = [m["yahoo"] for m in cur.values()] + list(bd.DRIVERS.values())
    data = yf.download(tickers, period="4y", interval="1d", group_by="ticker", progress=False, threads=True,
                       auto_adjust=False)
    ccy, drv = {}, {}
    for c, m in cur.items():
        try:
            df = data[m["yahoo"]][["Close", "High", "Low"]].dropna()
        except Exception:
            continue
        df = df[df["Close"] > 0]
        if len(df) >= 600:
            ccy[c] = df["Close"]
            bd.HL[c] = pd.DataFrame({"high": df["High"], "low": df["Low"]})
    for k, t in bd.DRIVERS.items():
        try:
            s = data[t]["Close"].dropna()
        except Exception:
            continue
        if len(s) >= 400:
            drv[k] = s
    bd.log(f"backtest : {len(ccy)} devises, {len(drv)} facteurs")
    return ccy, drv


def candidates(ccy: dict, drv: dict, cur: dict, start: int) -> list[dict]:
    """Tous les signaux candidats, jour par jour, avec le seuil de divergence le plus bas de la grille."""
    loose = {"div_z": min(GRID["div_z"]), "k": 1.0, "h": 10}
    out = []
    dates = sorted(set().union(*[set(s.index) for s in ccy.values()]))
    for d in dates[start:]:
        stats, divs = {}, {}
        for c, s in ccy.items():
            sub = s[s.index <= d]
            if len(sub) < 300 or sub.index[-1] != d:
                continue
            try:
                stats[c] = bd.ccy_stats(sub)
            except Exception:
                continue
            k = bd.CCY_DRIVER.get(c)
            if k in drv:
                dv = bd.divergence(sub, drv[k][drv[k].index <= d])
                if dv:
                    divs[c] = dv
        if not stats:
            continue
        for i in bd.build_ideas(stats, divs, NEUTRAL, {}, cur, [], {}, loose):
            st = stats[i["ccy"]]
            out.append({"date": d, "ccy": i["ccy"], "kind": i["kind"], "side": i["side"], "score": i["score"],
                        "z": abs(i["div"]["z"]) if i.get("div") else None, "last": st["last"], "sig_d": st["sig_d"]})
    return out


def run(cands: list[dict], ccy: dict, p: dict) -> list[dict]:
    trades, busy = [], {}
    for x in cands:
        if x["score"] < 45 or (x["kind"] == "divergence" and x["z"] < p["div_z"]):
            continue                                  # mêmes règles que le suivi en direct : score ≥ 45
        key = (x["ccy"], x["kind"])
        if key in busy and x["date"] <= busy[key]:
            continue
        k = p["k"] * (1.2 if x["kind"] == "breakout" else 1.0)
        move = x["last"] * x["sig_d"] * math.sqrt(p["h"]) * k
        sgn = 1 if x["side"] == "buy" else -1
        e, s, tg = x["last"], x["last"] - sgn * move, x["last"] + sgn * 1.5 * move
        c = ccy[x["ccy"]]
        hl = bd.HL[x["ccy"]]
        r = track.evaluate(x["side"], e, s, tg, x["date"], p["h"], hl["high"], hl["low"], c)
        if r["status"] == "open":
            continue                                  # trop récent pour être noté
        busy[key] = pd.Timestamp(r["exit_date"])
        trades.append({"date": x["date"].strftime("%Y-%m-%d"), "ccy": x["ccy"], "kind": x["kind"], "side": x["side"],
                       "score": x["score"], "entry": round(e, 6), "stop": round(s, 6), "target": round(tg, 6)} | r)
    return trades


def main():
    try:
        prev = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    if not FORCE and prev.get("date") == bd.TODAY.isoformat():
        bd.log("backtest déjà fait aujourd'hui")
        return
    t0 = time.time()
    seed = json.loads((bd.ROOT / "data" / "em_desk.json").read_text(encoding="utf-8"))
    ccy, drv = load(seed)
    if len(ccy) < 8:
        bd.log("backtest : pas assez de données, on garde la version précédente")
        return
    n = max(len(s) for s in ccy.values())
    start = max(300, n - 520)                         # ~2 ans de test après 300 séances d'historique
    cands = candidates(ccy, drv, seed["currencies"], start)
    bd.log(f"backtest : {len(cands)} signaux candidats en {time.time() - t0:.0f} s")
    if not cands:
        return
    days = sorted({x["date"] for x in cands})
    cut = days[len(days) // 2]
    grid = []
    for div_z, k, h in itertools.product(GRID["div_z"], GRID["k"], GRID["h"]):
        p = {"div_z": div_z, "k": k, "h": h}
        tr = run(cands, ccy, p)
        ins = [t for t in tr if pd.Timestamp(t["date"]) < cut]
        oos = [t for t in tr if pd.Timestamp(t["date"]) >= cut]
        grid.append({"params": p, "in_sample": track.summary(ins), "out_of_sample": track.summary(oos),
                     "all": track.summary(tr), "default": p == bd.DEFAULT_PARAMS})
    default = next(g for g in grid if g["default"])
    eligible = [g for g in grid if g["in_sample"].get("n", 0) >= 30]
    best = max(eligible, key=lambda g: g["in_sample"]["avg_R"]) if eligible else default
    b_oos, d_oos = best["out_of_sample"], default["out_of_sample"]
    adopted = (best is not default and best["in_sample"].get("avg_R", -9) > 0
               and b_oos.get("n", 0) >= 20 and b_oos.get("avg_R", -9) > 0
               and b_oos.get("avg_R", -9) >= d_oos.get("avg_R", -9) + 0.05)
    if best is default:
        reason = "The default settings are already the best on the first half."
    elif best["in_sample"].get("avg_R", -9) <= 0:
        reason = ("No setting made money on the first half, so the defaults stay: a less bad setting is not a good one "
                  "(protection against overfitting).")
    elif adopted:
        reason = (f"The best settings on the first half also beat the defaults on the second half "
                  f"({b_oos['avg_R']:+.2f}R vs {d_oos.get('avg_R', 0):+.2f}R per trade), so they are adopted.")
    else:
        reason = ("The best settings on the first half did not clearly beat the defaults on the second half, "
                  "so the defaults stay (protection against overfitting).")
    active = best["params"] if adopted else bd.DEFAULT_PARAMS
    trades = run(cands, ccy, active)
    curve, cum = [], 0.0
    for t in sorted(trades, key=lambda t: t["exit_date"]):
        cum += t["R"]
        curve.append({"d": t["exit_date"], "R": round(cum, 2)})
    out = {"generated_at": bd.NOW.isoformat(timespec="seconds"), "date": bd.TODAY.isoformat(),
           "period": {"start": days[0].strftime("%Y-%m-%d"), "end": days[-1].strftime("%Y-%m-%d"),
                      "split": cut.strftime("%Y-%m-%d"), "days": len(days)},
           "notes": ["Signals use only the data known on each day.",
                     "No risk regime, CFTC positioning or central bank dates in the score: no free history.",
                     "Daily highs and lows; no transaction costs."],
           "calibration": {"grid": sorted(grid, key=lambda g: -g["in_sample"].get("avg_R", -9)),
                           "best": best["params"], "adopted": adopted, "active": active, "reason": reason,
                           "default": bd.DEFAULT_PARAMS},
           "current": {"params": active, "summary": track.summary(trades), "breakdown": track.breakdown(trades),
                       "curve": curve, "trades": sorted(trades, key=lambda t: t["date"])[-80:]}}
    OUT.write_text(json.dumps(out, ensure_ascii=False, default=float), encoding="utf-8")
    bd.log(f"backtest.json : {len(trades)} trades, {out['current']['summary']}, calibrage adopté : {adopted} "
           f"({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    sys.exit(main())
