"""Deuxième source de données : sources officielles ou indépendantes de Yahoo, pour vérifier les prix.

- BCE : cours de référence quotidiens (14h15, heure de Francfort), convertis en USD/devise.
- FRED (Réserve fédérale de Saint-Louis) : changes H.10 (midi à New York), indices, VIX, pétrole, bitcoin.
- Banque de la République de Colombie : TRM officiel du peso colombien (via datos.gov.co).
- Stooq : clôtures quotidiennes d'indices hors États-Unis et de l'or.
- Finnhub : cotation des actions (clé FINNHUB_API_KEY).

Chaque fonction renvoie une pd.Series datée (ou un dict) et ne lève jamais d'erreur : en cas de panne, série vide.
Ces sources publient une valeur par jour : elles vérifient des clôtures, pas les mouvements en cours de séance.
"""
from __future__ import annotations

import io
import os
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import pandas as pd
import requests

UA = {"User-Agent": "Mozilla/5.0 (compatible; terminal-data-check/1.0)"}

# Séries FRED « nombre d'unités de devise pour 1 USD » (H.10). Les séries publiées en USD par devise sont inversées.
FRED_FX = {"BRL": "DEXBZUS", "MXN": "DEXMXUS", "ZAR": "DEXSFUS", "KRW": "DEXKOUS", "INR": "DEXINUS",
           "TWD": "DEXTAUS", "CNH": "DEXCHUS"}
ECB_FX = {"BRL": "BRL", "MXN": "MXN", "ZAR": "ZAR", "TRY": "TRY", "PLN": "PLN", "HUF": "HUF", "ILS": "ILS",
          "INR": "INR", "KRW": "KRW", "IDR": "IDR", "CNH": "CNY"}


def _get(url: str, **kw) -> requests.Response | None:
    try:
        r = requests.get(url, headers=UA, timeout=(5, 12), **kw)
        return r if r.ok else None
    except Exception:
        return None


def ecb_usd_rates(days: int = 90) -> dict[str, pd.Series]:
    """USD/devise d'après les cours de référence BCE (devise par EUR ÷ USD par EUR)."""
    url = ("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml" if days <= 90
           else "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml")
    r = _get(url)
    if r is None:
        return {}
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError:
        return {}
    rows = {}
    for cube in root.iter():
        t = cube.attrib.get("time")
        if not t:
            continue
        rows[t] = {c.attrib["currency"]: float(c.attrib["rate"]) for c in cube if "currency" in c.attrib}
    out = {}
    for ours, code in ECB_FX.items():
        pts = {pd.Timestamp(t): v[code] / v["USD"] for t, v in rows.items() if code in v and "USD" in v}
        if pts:
            out[ours] = pd.Series(pts).sort_index()
    return out


def fred_series(series_id: str, start: date | None = None) -> pd.Series:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        return pd.Series(dtype=float)
    start = start or (date.today() - timedelta(days=60))
    r = _get("https://api.stlouisfed.org/fred/series/observations",
             params={"series_id": series_id, "api_key": key, "file_type": "json", "observation_start": str(start)})
    if r is None:
        return pd.Series(dtype=float)
    pts = {}
    for o in r.json().get("observations", []):
        try:
            pts[pd.Timestamp(o["date"])] = float(o["value"])
        except (ValueError, KeyError):
            continue           # « . » = jour sans valeur
    return pd.Series(pts, dtype=float).sort_index()


def fred_fx(start: date | None = None) -> dict[str, pd.Series]:
    return {c: s for c, sid in FRED_FX.items() if len(s := fred_series(sid, start))}


def trm_cop(days: int = 90) -> pd.Series:
    """TRM officiel (pesos colombiens pour 1 USD). Chaque valeur vaut du jour « vigenciadesde » au jour « vigenciahasta »."""
    r = _get("https://www.datos.gov.co/resource/32sa-8pi3.json",
             params={"$order": "vigenciadesde DESC", "$limit": str(days)})
    if r is None:
        return pd.Series(dtype=float)
    pts = {}
    try:
        for x in r.json():
            pts[pd.Timestamp(x["vigenciadesde"][:10])] = float(x["valor"])
    except Exception:
        return pd.Series(dtype=float)
    return pd.Series(pts, dtype=float).sort_index()


def official_fx(days: int = 90) -> dict[str, tuple[str, pd.Series]]:
    """Pour chaque devise EM : (nom de la source, série USD/devise). BCE d'abord (publiée le jour même), puis FRED, puis TRM."""
    out = {c: ("ECB reference rate", s) for c, s in ecb_usd_rates(days).items()}
    for c, s in fred_fx(date.today() - timedelta(days=days)).items():
        out.setdefault(c, ("FRED H.10 (noon New York)", s))
    cop = trm_cop(days)
    if len(cop):
        out["COP"] = ("Banco de la República (TRM)", cop)
    return out


_STOOQ_DOWN = False


def stooq(symbol: str) -> pd.Series:
    global _STOOQ_DOWN
    if _STOOQ_DOWN:                      # une panne ou un blocage : on n'insiste pas pour les autres symboles
        return pd.Series(dtype=float)
    r = _get("https://stooq.com/q/d/l/", params={"s": symbol, "i": "d"})
    if r is None or not r.text.startswith("Date"):
        _STOOQ_DOWN = True
        return pd.Series(dtype=float)
    try:
        df = pd.read_csv(io.StringIO(r.text), parse_dates=["Date"])
        return df.set_index("Date")["Close"].dropna().iloc[-90:]
    except Exception:
        return pd.Series(dtype=float)


def finnhub_quote(symbol: str) -> dict | None:
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not key:
        return None
    r = _get("https://finnhub.io/api/v1/quote", params={"symbol": symbol, "token": key})
    if r is None:
        return None
    q = r.json()
    return q if q.get("c") else None


def compare(yahoo: pd.Series, other: pd.Series, tol: float, mode: str = "level", days: int = 20) -> dict:
    """Compare deux séries datées sur leurs jours communs (les 20 derniers).
    mode « level » : écart de niveau ; mode « change » : écart entre variations quotidiennes (sources de nature différente).
    Statut : ok, check (le dernier jour commun dépasse la tolérance), history (un jour passé dépasse 2 × la tolérance), n/a."""
    if yahoo is None or other is None or not len(yahoo) or not len(other):
        return {"status": "n/a"}
    y = yahoo.copy()
    y.index = pd.to_datetime(y.index).tz_localize(None).normalize()
    o = other.copy()
    o.index = pd.to_datetime(o.index).tz_localize(None).normalize()
    y = y[~y.index.duplicated(keep="last")]
    o = o[~o.index.duplicated(keep="last")]
    if mode == "change":
        y, o = y.pct_change() * 100, o.pct_change() * 100
    df = pd.concat([y, o], axis=1, join="inner").dropna().iloc[-days:]
    if df.empty:
        return {"status": "n/a"}
    if mode == "change":
        dev = (df.iloc[:, 0] - df.iloc[:, 1]).abs()          # en points de %
    else:
        dev = (df.iloc[:, 0] / df.iloc[:, 1] - 1).abs() * 100  # en %
    last = float(dev.iloc[-1])
    worst_day = dev.idxmax()
    st = "check" if last > tol else "history" if float(dev.max()) > 2 * tol else "ok"
    return {"status": st, "date": df.index[-1].strftime("%Y-%m-%d"), "yahoo": round(float(df.iloc[-1, 0]), 4),
            "other": round(float(df.iloc[-1, 1]), 4), "dev": round(last, 2), "max_dev": round(float(dev.max()), 2),
            "max_dev_date": worst_day.strftime("%Y-%m-%d"), "days": int(len(df)), "mode": mode, "tol": tol}
