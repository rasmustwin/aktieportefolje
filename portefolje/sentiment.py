"""Nyheder og stemning pr. aktie.

Overskrifter hentes fra Yahoo Finance' søge-API (gratis, ingen nøgle, kun læsning).
Stemningen måles med et lille finansordforråd inspireret af Loughran og McDonald,
med håndtering af negationer. Det er groft: ordbaserede metoder rammer kun omkring
halvdelen af overskrifterne rigtigt i forhold til menneskelig vurdering, så tallet
skal læses som en temperatur på nyhedsstrømmen, ikke som en forudsigelse.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timedelta, timezone

POS = {
    "beat": 2, "beats": 2, "tops": 1.5, "topped": 1.5, "surge": 2, "surges": 2, "surged": 2, "soar": 2, "soars": 2,
    "soared": 2, "jump": 1.5, "jumps": 1.5, "jumped": 1.5, "rally": 1.5, "rallies": 1.5, "gain": 1, "gains": 1,
    "rise": 1, "rises": 1, "rose": 1, "climb": 1, "climbs": 1, "record": 1.5, "high": 0.5, "highs": 0.8,
    "upgrade": 2.5, "upgrades": 2.5, "upgraded": 2.5, "outperform": 1.5, "overweight": 1.5, "buy": 1,
    "raise": 1.5, "raises": 1.5, "raised": 1.5, "boost": 1.5, "boosts": 1.5, "lifted": 1.2, "lifts": 1.2,
    "strong": 1.2, "stronger": 1.2, "robust": 1.2, "growth": 0.8, "grow": 0.8, "grows": 0.8, "profit": 0.8,
    "profitable": 1.2, "approval": 2, "approved": 2, "approves": 2, "wins": 1.5, "win": 1.2, "won": 1.2,
    "breakthrough": 2, "positive": 1.2, "success": 1.5, "successful": 1.5, "expands": 1, "expansion": 0.8,
    "partnership": 0.8, "deal": 0.5, "contract": 0.6, "accelerate": 1, "accelerates": 1, "momentum": 0.6,
    "bullish": 2, "optimistic": 1.2, "upside": 1, "opportunity": 0.6, "undervalued": 1.2, "cheap": 0.6,
    "dividend": 0.4, "buyback": 1.2, "repurchase": 1, "milestone": 1, "launch": 0.6, "launches": 0.6,
    "exceeds": 1.5, "exceeded": 1.5, "improve": 1, "improves": 1, "improved": 1, "recovery": 1, "rebound": 1.2,
    "rebounds": 1.2, "top": 0.5, "best": 1, "leader": 0.8, "leads": 0.6, "demand": 0.5, "efficacy": 1, "up": 0.8, "good": 0.8, "upbeat": 1.5, "wins": 1.5,
}
NEG = {
    "miss": 2, "misses": 2, "missed": 2, "plunge": 2.5, "plunges": 2.5, "plunged": 2.5, "tumble": 2, "tumbles": 2,
    "slump": 2, "slumps": 2, "sink": 1.5, "sinks": 1.5, "sank": 1.5, "drop": 1.2, "drops": 1.2, "dropped": 1.2,
    "fall": 1, "falls": 1, "fell": 1, "decline": 1.2, "declines": 1.2, "slide": 1.2, "slides": 1.2, "crash": 2.5,
    "downgrade": 2.5, "downgrades": 2.5, "downgraded": 2.5, "underperform": 1.5, "underweight": 1.5, "sell": 1,
    "cut": 1.5, "cuts": 1.5, "lowers": 1.5, "lowered": 1.5, "slash": 2, "slashes": 2, "weak": 1.5, "weaker": 1.5,
    "weakness": 1.5, "loss": 1.2, "losses": 1.2, "lawsuit": 2, "sued": 2, "probe": 2, "investigation": 2,
    "fraud": 3, "recall": 2, "recalls": 2, "fine": 1, "fined": 2, "penalty": 1.5, "delay": 1.5, "delays": 1.5,
    "delayed": 1.5, "halt": 1.8, "halts": 1.8, "fails": 2, "failed": 2, "failure": 2, "warning": 1.5, "warns": 1.8,
    "risk": 0.6, "risks": 0.6, "concern": 1.2, "concerns": 1.2, "fears": 1.5, "fear": 1.2, "bearish": 2,
    "overvalued": 1.5, "expensive": 0.8, "bubble": 1.5, "layoffs": 1.5, "layoff": 1.5, "resigns": 1.2,
    "lawsuits": 2, "tariff": 1, "tariffs": 1, "ban": 1.5, "pressure": 0.8, "pressures": 0.8, "headwinds": 1.2,
    "slowdown": 1.5, "slowing": 1.2, "slows": 1.2, "disappoint": 2, "disappoints": 2, "disappointing": 2,
    "worst": 1.5, "low": 0.5, "lows": 0.8, "selloff": 2, "sell-off": 2, "volatile": 0.6, "uncertainty": 1,
    "short": 0.5, "dilution": 1.5, "plummets": 2.5, "plummet": 2.5, "rejects": 1.5, "rejected": 1.5,
    "shortfall": 1.8, "trims": 1, "trimmed": 1, "erosion": 1.2, "competition": 0.6, "glut": 1.2, "down": 1.0, "bad": 1.2, "lower": 0.8, "sues": 2,
}
NEGATORS = {"not", "no", "never", "without", "fails", "fail", "despite", "isn't", "aren't", "won't", "can't"}
INTENS = {"sharply": 1.5, "significantly": 1.3, "massive": 1.4, "huge": 1.3, "record": 1.2, "biggest": 1.3}
_word = re.compile(r"[a-zA-Z][a-zA-Z'\-]+")


def score_text(text: str) -> float:
    """Stemning for en overskrift mellem -1 og 1."""
    words = [w.lower() for w in _word.findall(text or "")]
    total = 0.0
    for i, w in enumerate(words):
        v = POS.get(w, 0.0) - NEG.get(w, 0.0)
        if not v:
            continue
        window = words[max(0, i - 3):i]
        if any(n in NEGATORS for n in window):
            v = -0.7 * v
        if i and words[i - 1] in INTENS:
            v *= INTENS[words[i - 1]]
        total += v
    return math.tanh(total / 2.5)


def fetch_news(yf, symbol: str, navn: str, max_age_days: int = 30) -> list[dict]:
    """Overskrifter om et papir. Kun GET mod Yahoo Finance' søge-API."""
    if yf is None:
        return []
    base = symbol.split(".")[0].upper()
    words = [w for w in re.findall(r"[A-Za-zÆØÅæøå]{3,}", navn or "") if w.lower() not in {"inc", "corp", "holding", "the", "and", "company", "technologies", "group"}]
    first = words[0].lower() if words else base.lower()
    items: dict[str, dict] = {}
    for q in dict.fromkeys([symbol, base, navn]):
        if not q:
            continue
        try:
            res = yf.Search(q, max_results=1, news_count=25).news or []
        except Exception:
            res = []
        for n in res:
            rel = [str(t).split(".")[0].upper() for t in (n.get("relatedTickers") or [])]
            title = n.get("title") or ""
            if base not in rel and first not in title.lower():
                continue
            items[n.get("uuid") or title] = n
        if len(items) >= 8:
            break
        time.sleep(0.2)
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    out = []
    for n in items.values():
        ts = n.get("providerPublishTime")
        if not ts:
            continue
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        if dt < cutoff:
            continue
        rel = [str(t).split(".")[0].upper() for t in (n.get("relatedTickers") or [])]
        title = n.get("title") or ""
        # Nyheder, der handler om mange selskaber, tæller mindre
        focus = 1.0 if (rel[:1] == [base] or first in title.lower()) else 0.5 / max(1, len(rel) ** 0.5)
        out.append(dict(tid=dt.isoformat(), titel=title, kilde=n.get("publisher"), link=n.get("link"),
                        score=round(score_text(title), 3), vaegt=round(focus, 3)))
    out.sort(key=lambda x: x["tid"], reverse=True)
    return out


def summarize(news: list[dict], ratings: list[dict] | None = None, half_life_days: float = 5.0) -> dict:
    """Samlet stemning med vægt efter alder og fokus, nyhedsmængde og analytikerbevægelser."""
    now = datetime.now(timezone.utc)
    num = den = 0.0
    n7 = n30 = pos = neg = 0
    for n in news:
        age = (now - datetime.fromisoformat(n["tid"])).total_seconds() / 86400
        w = n["vaegt"] * 0.5 ** (age / half_life_days)
        num += w * n["score"]
        den += w
        n30 += 1
        n7 += age <= 7
        pos += n["score"] > 0.15
        neg += n["score"] < -0.15
    news_s = num / den if den else None
    r = ratings or []
    up = sum(1 for x in r if "up" in (x.get("handling") or "").lower() or (x.get("maal") and x.get("maal_foer") and x["maal"] > x["maal_foer"]))
    dn = sum(1 for x in r if "down" in (x.get("handling") or "").lower() or (x.get("maal") and x.get("maal_foer") and x["maal"] < x["maal_foer"]))
    # Få ændringer tæller mindre end mange
    rev = (up - dn) / (up + dn) * min(1.0, (up + dn) / 4) if up + dn else None
    parts = [(news_s, 0.6), (rev, 0.4)]
    parts = [(v, w) for v, w in parts if v is not None]
    total = sum(v * w for v, w in parts) / sum(w for _, w in parts) if parts else None
    buzz = round(n7 / 7, 2) if n30 else None  # nyheder pr. dag den seneste uge
    return dict(nyheder=round(news_s, 3) if news_s is not None else None, revisioner=round(rev, 3) if rev is not None else None,
                stemning=round(total, 3) if total is not None else None, antal_7d=n7, antal_30d=n30,
                positive=pos, negative=neg, buzz=buzz)
