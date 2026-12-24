"""Suivi des idées de trade : chaque idée est notée gagnée, perdue ou expirée à partir des plus hauts et plus bas quotidiens.

Règles (les mêmes pour le suivi en direct et pour le backtest) :
- l'idée démarre le jour qui suit sa création, à son cours d'entrée ;
- gagnée si l'objectif est touché avant le stop, perdue si le stop est touché avant l'objectif ;
- si les deux sont touchés le même jour, on compte une perte (on ne sait pas lequel est venu en premier) ;
- expirée au bout de l'horizon (en séances) : on sort à la clôture, gain ou perte réel ;
- le résultat est exprimé en R, c'est-à-dire en multiples du risque pris (distance entre l'entrée et le stop).
"""
from __future__ import annotations

import pandas as pd


def evaluate(side: str, entry: float, stop: float, target: float, start: pd.Timestamp, horizon: int,
             high: pd.Series, low: pd.Series, close: pd.Series) -> dict:
    risk = abs(entry - stop)
    after = close.index[close.index > start]
    if not risk or not len(after):
        return {"status": "open"}
    days = after[:horizon]
    for i, d in enumerate(days):
        h, lo = float(high.get(d, close[d])), float(low.get(d, close[d]))
        if side == "buy":
            hit_stop, hit_tg = lo <= stop, h >= target
        else:
            hit_stop, hit_tg = h >= stop, lo <= target
        if hit_stop:
            return {"status": "lost", "exit_date": d.strftime("%Y-%m-%d"), "exit": stop, "R": -1.0, "days": i + 1}
        if hit_tg:
            return {"status": "won", "exit_date": d.strftime("%Y-%m-%d"), "exit": target,
                    "R": round(abs(target - entry) / risk, 2), "days": i + 1}
    if len(days) < horizon:
        last = days[-1]
        return {"status": "open", "mark": float(close[last]),
                "R_now": round((float(close[last]) - entry) / risk * (1 if side == "buy" else -1), 2), "days": len(days)}
    d = days[-1]
    px = float(close[d])
    return {"status": "expired", "exit_date": d.strftime("%Y-%m-%d"), "exit": px,
            "R": round((px - entry) / risk * (1 if side == "buy" else -1), 2), "days": horizon}


def summary(trades: list[dict]) -> dict:
    closed = [t for t in trades if t.get("status") in ("won", "lost", "expired")]
    n = len(closed)
    if not n:
        return {"n": 0}
    rs = [t["R"] for t in closed]
    wins = sum(1 for t in closed if t["R"] > 0)
    return {"n": n, "win_rate": round(wins / n * 100), "avg_R": round(sum(rs) / n, 2), "total_R": round(sum(rs), 1),
            "won": sum(1 for t in closed if t["status"] == "won"), "lost": sum(1 for t in closed if t["status"] == "lost"),
            "expired": sum(1 for t in closed if t["status"] == "expired")}


def score_bucket(score: float) -> str:
    return "75+" if score >= 75 else "60–74" if score >= 60 else "45–59" if score >= 45 else "<45"


def breakdown(trades: list[dict]) -> dict:
    out = {}
    for key, fn in (("kind", lambda t: t["kind"]), ("score", lambda t: score_bucket(t["score"])),
                    ("ccy", lambda t: t["ccy"])):
        groups = {}
        for t in trades:
            groups.setdefault(fn(t), []).append(t)
        out[key] = {g: summary(v) for g, v in sorted(groups.items())}
    return out
