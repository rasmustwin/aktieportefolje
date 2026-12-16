"""Kurser, valutakurser og stamdata fra gratis kilder.

Primær kilde er Yahoo Finance via `yfinance` (gratis, ingen nøgle). Alt
caches i data/cache, så dashboardet kan bygges offline, og vi kun henter det
nye ved hver opdatering. Kan et papir ikke findes, bruges seneste handelskurs
fra Nordnet-eksporten, eller en kurs du selv angiver i config.toml.

Modulet laver kun læsende HTTP-kald til offentlige kursdata. Det kender intet
til din Nordnet-konto.
"""
from __future__ import annotations

import json
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

try:  # yfinance er valgfri, så tests og offline-brug virker uden net
    import yfinance as yf
except Exception:  # pragma: no cover
    yf = None

# Foretrukne børser pr. ISIN-land (Yahoo-suffiks)
PREFERRED_SUFFIX = {
    "DK": [".CO"], "SE": [".ST"], "NO": [".OL"], "FI": [".HE"], "FO": [".CO", ".OL"],
    "DE": [".DE", ".F"], "FR": [".PA"], "NL": [".AS"],
    "US": [""], "IE": [".DE", ".AS", ".L", ".MI"], "LU": [".DE", ".AS", ".L"],
}


class PriceStore:
    def __init__(self, cache_dir: Path, offline: bool = False):
        self.dir = Path(cache_dir)
        (self.dir / "prices").mkdir(parents=True, exist_ok=True)
        self.meta_path = self.dir / "instruments.json"
        self.meta: dict = json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}
        self.offline = offline or yf is None
        self._series: dict[str, pd.Series] = {}

    # ---------- stamdata ----------
    def save(self) -> None:
        self.meta_path.write_text(json.dumps(self.meta, indent=1, ensure_ascii=False, default=str))

    def resolve(self, isin: str, navn: str, valuta_hint: str = "", manual: str | None = None) -> dict | None:
        """Find Yahoo-symbol for et ISIN. Resultatet caches."""
        if not isin:
            return None
        if manual:
            m = self.meta.get(isin, {})
            if m.get("symbol") != manual:
                m = {"symbol": manual, "isin": isin, "navn": navn}
                self.meta[isin] = m
                self._enrich(isin)
            return self.meta[isin]
        if isin in self.meta and (self.meta[isin].get("symbol") or self.meta[isin].get("not_found_at", "") > str(date.today() - timedelta(days=1))):
            m = self.meta[isin]
            if m.get("symbol") and not self.offline and m.get("opdateret", "") < str(date.today()):
                self._enrich(isin)  # nøgletal og analytikere opdateres én gang om dagen
            return m if m.get("symbol") else None
        if self.offline:
            return None
        quotes = []
        import re as _re
        clean = _re.sub(r"\b(ADR|Common Stock|Inc\.?|A/S|AB|ASA|Holding|Ltd|PLC|PBC|Class [A-C])\b", "", navn or "", flags=_re.I).strip()
        for q in dict.fromkeys([isin, navn, clean]):
            try:
                quotes = yf.Search(q, max_results=10, news_count=0).quotes
            except Exception:
                quotes = []
            if quotes:
                break
        if not quotes:
            self.meta[isin] = {"isin": isin, "navn": navn, "symbol": None, "not_found_at": str(date.today())}
            return None
        country = isin[:2]
        suffixes = PREFERRED_SUFFIX.get(country, [""])

        def score(q):
            sym = q.get("symbol", "")
            s = 0
            for i, suf in enumerate(suffixes):
                if (suf and sym.endswith(suf)) or (suf == "" and "." not in sym):
                    s += 10 - i
                    break
            if q.get("quoteType") in ("EQUITY", "ETF", "MUTUALFUND"):
                s += 2
            return s

        best = max(quotes, key=score)
        self.meta[isin] = {"symbol": best["symbol"], "isin": isin, "navn": navn,
                           "yahoo_navn": best.get("longname") or best.get("shortname"),
                           "type": best.get("quoteType"), "sektor": best.get("sectorDisp") or best.get("sector"),
                           "branche": best.get("industryDisp") or best.get("industry")}
        self._enrich(isin)
        return self.meta[isin]

    def _enrich(self, isin: str) -> None:
        m = self.meta[isin]
        if self.offline or not m.get("symbol"):
            return
        try:
            info = yf.Ticker(m["symbol"]).info or {}
        except Exception:
            info = {}
        m["valuta"] = info.get("currency") or m.get("valuta")
        m["land"] = info.get("country") or m.get("land")
        m["sektor"] = info.get("sector") or m.get("sektor") or _fund_sector(m)
        m["branche"] = info.get("industry") or m.get("branche")
        m["type"] = info.get("quoteType") or m.get("type")
        for k in INFO_FIELDS:
            if info.get(k) is not None:
                m[k] = info[k]
        m.update(_extra(m["symbol"], m.get("type")))
        m["opdateret"] = str(date.today())

    def watch(self, symbol: str) -> dict:
        """Stamdata og nøgletal for et symbol uden ISIN (overvågning og ETF-beholdninger)."""
        key = "sym:" + symbol
        m = self.meta.get(key) or {"symbol": symbol, "isin": key}
        self.meta[key] = m
        if not self.offline and m.get("opdateret", "") < str(date.today()):
            self._enrich(key)
        return m

    # ---------- tidsserier ----------
    def _path(self, symbol: str) -> Path:
        return self.dir / "prices" / f"{symbol.replace('/', '_').replace('^', 'IDX_')}.csv"

    def history(self, symbol: str, start: date) -> pd.Series:
        """Daglige lukkekurser (ujusteret for udbytte, justeret for split)."""
        if symbol in self._series:
            return self._series[symbol]
        p = self._path(symbol)
        s = pd.Series(dtype=float)
        if p.exists():
            s = pd.read_csv(p, index_col=0, parse_dates=True).iloc[:, 0]
        need_from = start if s.empty else (s.index.max().date() - timedelta(days=5))
        if s.empty or s.index.min().date() > start + timedelta(days=7):
            need_from = start
        if not self.offline and need_from <= date.today():
            try:
                h = yf.Ticker(symbol).history(start=need_from, auto_adjust=False, actions=False)
                if not h.empty:
                    new = h["Close"]
                    new.index = new.index.tz_localize(None).normalize()
                    s = pd.concat([s, new])
                    s = s[~s.index.duplicated(keep="last")].sort_index()
                    s.to_frame("close").to_csv(p)
                time.sleep(0.2)
            except Exception:
                pass
        s = s.dropna()
        self._series[symbol] = s
        return s

    def fx(self, currency: str, start: date) -> pd.Series:
        """DKK pr. 1 enhed valuta."""
        if not currency or currency.upper() == "DKK":
            return pd.Series(dtype=float)
        cur = currency.upper()
        return self.history(f"{cur}DKK=X", start)


def _fund_sector(m: dict) -> str | None:
    t = (m.get("type") or "").upper()
    if t in ("ETF", "MUTUALFUND"):
        return "Fonde og ETF'er"
    return None


INFO_FIELDS = ("trailingPE", "forwardPE", "dividendYield", "beta", "marketCap", "priceToBook",
               "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "targetMeanPrice", "targetLowPrice", "targetHighPrice",
               "recommendationKey", "recommendationMean", "numberOfAnalystOpinions", "longBusinessSummary",
               "longName", "shortName", "revenueGrowth", "earningsGrowth", "profitMargins", "grossMargins",
               "operatingMargins", "returnOnEquity", "debtToEquity", "freeCashflow", "totalRevenue",
               "enterpriseToEbitda", "currentPrice", "netExpenseRatio", "annualReportExpenseRatio", "totalAssets")


def _extra(symbol: str, qtype: str | None) -> dict:
    """Analytikernes seneste op- og nedgraderinger samt ETF'ers største beholdninger. Kun læsning."""
    out: dict = {}
    try:
        t = yf.Ticker(symbol)
        if qtype in ("ETF", "MUTUALFUND"):
            th = t.funds_data.top_holdings
            if th is not None and not th.empty:
                out["top"] = [{"symbol": str(i), "navn": str(r.get("Name", i)), "pct": float(r.get("Holding Percent", 0))}
                              for i, r in th.head(15).iterrows()]
        else:
            ud = t.upgrades_downgrades
            if ud is not None and not ud.empty:
                ud = ud[ud.index >= pd.Timestamp(date.today() - timedelta(days=120))].head(12)
                out["ratings"] = [{"dato": str(i.date()), "firma": str(r.get("Firm", "")), "handling": str(r.get("Action", "")),
                                   "til": str(r.get("ToGrade", "")), "fra": str(r.get("FromGrade", "")),
                                   "maal": float(r["currentPriceTarget"]) if r.get("currentPriceTarget") == r.get("currentPriceTarget") and r.get("currentPriceTarget") else None,
                                   "maal_foer": float(r["priorPriceTarget"]) if r.get("priorPriceTarget") == r.get("priorPriceTarget") and r.get("priorPriceTarget") else None}
                                  for i, r in ud.iterrows()]
    except Exception:
        pass
    return out


def value_at(series: pd.Series, d: date) -> float | None:
    """Seneste kendte værdi på eller før dato d."""
    if series is None or series.empty:
        return None
    s = series[series.index <= pd.Timestamp(d)]
    if s.empty:
        return None
    return float(s.iloc[-1])


def gbp_fix(currency: str, price: float) -> tuple[str, float]:
    if currency == "GBp":
        return "GBP", price / 100.0
    if currency == "ZAc":
        return "ZAR", price / 100.0
    return currency, price
