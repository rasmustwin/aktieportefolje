"""Samler data, kurser, skat og analyser til ét datasæt til dashboardet."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .config import SATS_ASK, Config
from .ledger import Ledger, build_ledger
from .nordnet_csv import load_exports
from .prices import PriceStore, gbp_fix, value_at
from .tax import YearTax, carry_forward, classify, harvest_plan
from . import sentiment as senti

TODAY = date.today()


def load_abis(data_dir: Path) -> set[str] | None:
    """Læs ISIN'er fra Skattestyrelsens ABIS-liste, hvis du har lagt den i data/."""
    files = sorted(Path(data_dir).glob("*abis*.xls*")) + sorted(Path(data_dir).glob("*ABIS*.xls*"))
    if not files:
        return None
    isins: set[str] = set()
    for f in files:
        try:
            sheets = pd.read_excel(f, sheet_name=None, dtype=str)
        except Exception:
            continue
        for df in sheets.values():
            for col in df.columns:
                vals = df[col].dropna().astype(str).str.strip()
                isins.update(v for v in vals if len(v) == 12 and v[:2].isalpha() and v[2:].isalnum())
    return isins or None


class Portfolio:
    def __init__(self, cfg: Config, offline: bool = False):
        self.cfg = cfg
        data = Path(cfg.data_dir)
        self.csv_files = sorted((data / "nordnet").glob("*.csv")) or sorted(data.glob("*.csv"))
        if not self.csv_files:
            raise SystemExit(f"Fandt ingen Nordnet-eksporter i {data / 'nordnet'}. Læg dine CSV-filer der.")
        self.manual_files = sorted((data / "manuelle").glob("*.csv"))
        self.df = load_exports(self.csv_files, self.manual_files)
        if "symbol" in self.df.columns:  # symboler fra manuelle posteringer (fx nye fonde)
            for isin, navn, sym in self.df.loc[self.df["manuel"], ["isin", "navn", "symbol"]].values:
                if sym:
                    self.cfg.symboler.setdefault(isin or f"NAVN:{navn}", sym)
        self.led: Ledger = build_ledger(self.df, cfg.kostpris)
        self.prices = PriceStore(data / "cache", offline=offline)
        self.abis = load_abis(data)
        self.start = min(s["dato"] for s in self.led.snapshots)
        self.warnings = list(self.led.warnings)
        self._fx_cache: dict[str, pd.Series] = {}

    # ---------------- kurser ----------------
    def instrument(self, key: str, navn: str, valuta_hint: str) -> dict:
        isin = key if not key.startswith("NAVN:") else ""
        if not isin and self.cfg.symboler.get(key):  # manuelt papir uden ISIN, men med symbol
            return self.prices.resolve(key, navn, valuta_hint, self.cfg.symboler[key]) or {}
        m = self.prices.resolve(isin, navn, valuta_hint, self.cfg.symboler.get(isin)) if isin else None
        return m or {}

    def fx_series(self, cur: str) -> pd.Series:
        if cur not in self._fx_cache:
            self._fx_cache[cur] = self.prices.fx(cur, self.start)
        return self._fx_cache[cur]

    def price_dkk_series(self, key: str, navn: str, valuta_hint: str) -> tuple[pd.Series, dict]:
        """Daglig kurs i DKK for et papir. Tom serie hvis ukendt."""
        m = self.instrument(key, navn, valuta_hint)
        sym = m.get("symbol")
        if not sym:
            return pd.Series(dtype=float), m
        s = self.prices.history(sym, self.start)
        if s.empty:
            return s, m
        cur = m.get("valuta") or valuta_hint or "DKK"
        factor = 1.0
        if cur in ("GBp", "GBX"):
            cur, factor = "GBP", 0.01
        s = s * factor
        if cur != "DKK":
            fx = self.fx_series(cur)
            if fx.empty:
                return pd.Series(dtype=float), m
            fx = fx.reindex(s.index.union(fx.index)).ffill().reindex(s.index)
            s = (s * fx).dropna()
        return s, m

    # ---------------- beholdning over tid ----------------
    def qty_series(self) -> dict[tuple[str, str], pd.Series]:
        snaps = pd.DataFrame(self.led.snapshots)
        snaps["dato"] = pd.to_datetime(snaps["dato"])
        out = {}
        for (depot, key), g in snaps.groupby(["depot", "key"]):
            s = g.groupby("dato")["antal"].last()
            out[(depot, key)] = s
        return out

    def cash_series(self) -> dict[str, pd.Series]:
        sal = pd.DataFrame(self.led.saldo)
        out = {}
        if sal.empty:
            return out
        sal["dato"] = pd.to_datetime(sal["dato"])
        sal["_id"] = pd.to_numeric(sal["id"], errors="coerce")
        for depot, g in sal.groupby("depot"):
            g = g.sort_values(["dato", "_id"])
            out[depot] = g.groupby("dato")["saldo"].last()
        return out

    # ---------------- hovedberegning ----------------
    def build(self) -> dict:
        cfg, led = self.cfg, self.led
        qtys = self.qty_series()
        cash = self.cash_series()
        days = pd.bdate_range(pd.Timestamp(self.start), pd.Timestamp(TODAY))

        # Kursserier for alle papirer der nogensinde er ejet
        info: dict[tuple[str, str], dict] = {}
        series_dkk: dict[str, pd.Series] = {}
        for (depot, key), p in led.positions.items():
            if key in series_dkk:
                info[(depot, key)] = info.get((depot, key)) or {}
                continue
            s, m = self.price_dkk_series(key, p.navn, p.valuta)
            series_dkk[key] = s
            info[(depot, key)] = m
        self.prices.save()
        no_live: set[str] = set()
        for key in list(series_dkk):
            series_dkk[key] = self._anchor(key, series_dkk[key])
            if series_dkk[key] is None or series_dkk[key].empty:
                no_live.add(key)
                series_dkk[key] = self._trade_path(key, days)
            else:
                # Yahoo-historik starter efter dine første handler (fx nyt selskab med samme navn)
                tp = self._trade_path(key, days)
                s0 = series_dkk[key]
                if not tp.empty and tp.index[0] < s0.index[0] - pd.Timedelta(days=10):
                    series_dkk[key] = pd.concat([tp[tp.index < s0.index[0]], s0])

        # Fallback-kurser for papirer uden kursdata: manuel kurs, ellers seneste handelskurs
        fallback_px: dict[str, tuple[float, str]] = {}
        for (depot, key), p in led.positions.items():
            isin = p.isin
            if isin in cfg.kurser:
                k = cfg.kurser[isin]
                cur = k.get("valuta", "DKK")
                fx = 1.0 if cur == "DKK" else (value_at(self.fx_series(cur), TODAY) or float("nan"))
                fallback_px[key] = (float(k["kurs"]) * fx, "manuel kurs")
            elif key in no_live:
                if p.sidste_kurs and p.antal > 0:
                    cur = p.valuta or "DKK"
                    fx = 1.0 if cur == "DKK" else (value_at(self.fx_series(cur), p.sidste_handel or TODAY) or float("nan"))
                    if math.isnan(fx):
                        fallback_px[key] = (p.gns_kostpris, "kostpris (ingen kurs)")
                    else:
                        fallback_px[key] = (p.sidste_kurs * fx, f"seneste handel {p.sidste_handel}")

        manual_keys = {k for k, v in fallback_px.items() if v[1] == "manuel kurs"}

        def px_at(key: str, d: date) -> float | None:
            if key in manual_keys:
                return fallback_px[key][0]
            s = series_dkk.get(key)
            if s is not None and not s.empty:
                v = value_at(s, d)
                if v is not None:
                    return v
            return fallback_px[key][0] if key in fallback_px else None

        # ---------- aktuelle positioner ----------
        positions = []
        total_mv = 0.0
        for p in led.open_positions():
            m = info.get((p.depot, p.key), {})
            s = series_dkk.get(p.key)
            price = px_at(p.key, TODAY)
            kilde = "Yahoo Finance"
            if p.key in manual_keys:
                kilde = "manuel kurs"
            elif p.key in no_live:
                price = fallback_px[p.key][0] if p.key in fallback_px else price
                kilde = fallback_px[p.key][1] if p.key in fallback_px else "seneste handel"
            if price is None:
                price, kilde = p.gns_kostpris, "kostpris (ingen kurs)"
            mv = price * p.antal
            prev = value_at(s, TODAY - timedelta(days=1)) if s is not None and not s.empty and len(s) > 1 else None
            if s is not None and len(s) > 1:
                prev = float(s.iloc[-2])
                price_last = float(s.iloc[-1])
            else:
                price_last = price
            day_chg = (price_last / prev - 1) if prev else None
            klasse = classify(p.isin, p.navn, cfg, self.abis, m.get("type"))
            maal_pct = None
            if m.get("symbol") and m.get("targetMeanPrice"):
                raw = self.prices.history(m["symbol"], self.start)
                if not raw.empty and raw.iloc[-1]:
                    maal_pct = float(m["targetMeanPrice"]) / float(raw.iloc[-1]) - 1
            spark = []
            if s is not None and not s.empty:
                spark = [round(float(v), 2) for v in s[s.index >= pd.Timestamp(TODAY - timedelta(days=90))].values]
            positions.append(dict(
                depot=p.depot, depot_navn=cfg.depot_navn(p.depot), depot_type=cfg.depot_type(p.depot),
                key=p.key, isin=p.isin, navn=p.navn, symbol=m.get("symbol"), antal=p.antal,
                kostpris=p.kostpris_dkk, gns_kostpris=p.gns_kostpris, kurs_dkk=price,
                vaerdi=mv, urealiseret=mv - p.kostpris_dkk,
                urealiseret_pct=(mv / p.kostpris_dkk - 1) if p.kostpris_dkk else None,
                dag_pct=day_chg, valuta=m.get("valuta") or p.valuta or "DKK",
                sektor=("Fonde og ETF'er" if klasse in ("lager", "udloddende") else
                        SEKTOR_DA.get(m.get("sektor"), m.get("sektor") or "Ukendt")),
                land=LAND_DA.get(m.get("land"), m.get("land")) or _country_from_isin(p.isin), klasse=klasse, kursKilde=kilde,
                ukendt_kostpris=p.ukendt_kostpris, pe=m.get("trailingPE"), fpe=m.get("forwardPE"),
                udbytte_yield=m.get("dividendYield"), beta=m.get("beta"),
                maal=m.get("targetMeanPrice"), maal_pct=maal_pct, anbefaling=m.get("recommendationKey"),
                fwd_pe=m.get("forwardPE"), markedsvaerdi=m.get("marketCap"), pb=m.get("priceToBook"),
                branche=m.get("branche"), beskrivelse=(m.get("longBusinessSummary") or "")[:600],
                spark=spark,
            ))
            total_mv += mv
        for pos in positions:
            pos["vaegt"] = pos["vaerdi"] / total_mv if total_mv else 0
        positions.sort(key=lambda x: -x["vaerdi"])
        for pos in positions:
            if pos["kursKilde"] != "Yahoo Finance":
                self.warnings.append(f"{pos['navn']}: ingen live-kurs fundet, bruger {pos['kursKilde']}. "
                                     f"Angiv evt. symbol under [symboler] i config.toml.")
            if pos["ukendt_kostpris"]:
                self.warnings.append(f"{pos['navn']}: kostprisen er ukendt, så urealiseret gevinst er for høj.")

        # ---------- værdi over tid ----------
        value_df = pd.DataFrame(index=days)
        for depot in sorted({d for d, _ in qtys}):
            v = pd.Series(0.0, index=days)
            for (dp, key), q in qtys.items():
                if dp != depot:
                    continue
                qd = q.reindex(days.union(q.index)).ffill().reindex(days).fillna(0.0)
                if (qd == 0).all():
                    continue
                s = series_dkk.get(key)
                if s is not None and not s.empty:
                    pxd = s.reindex(days.union(s.index)).ffill().reindex(days)
                else:
                    pxd = pd.Series(np.nan, index=days)
                fb = fallback_px.get(key)
                if pxd.isna().all() and fb:
                    pxd = pd.Series(fb[0], index=days)
                # Ukendt kurs før første datapunkt: brug kostpris pr. styk som proxy
                snaps = [x for x in led.snapshots if x["depot"] == dp and x["key"] == key]
                cs = pd.Series({pd.Timestamp(x["dato"]): (x["kostpris_dkk"] / x["antal"] if x["antal"] else np.nan)
                                for x in snaps})
                cs = cs[~cs.index.duplicated(keep="last")].sort_index()
                csd = cs.reindex(days.union(cs.index)).ffill().reindex(days)
                pxd = pxd.fillna(csd).fillna(0.0)
                v = v + qd * pxd
            c = cash.get(depot)
            if c is not None:
                cd = c.reindex(days.union(c.index)).ffill().reindex(days).fillna(0.0)
                v = v + cd
            value_df[depot] = v
        value_df["total"] = value_df.sum(axis=1)
        self.value_df = value_df

        # Eksterne pengestrømme (indbetalinger og hævninger, ikke interne overførsler)
        flows = pd.DataFrame(led.cashflows)
        ext = pd.Series(0.0, index=days)
        dep_flows: dict[str, pd.Series] = {}
        if not flows.empty:
            flows["dato"] = pd.to_datetime(flows["dato"])
            e = flows[~flows["intern"]].groupby("dato")["beloeb_dkk"].sum()
            pos_ = np.minimum(days.searchsorted(e.index), len(days) - 1)
            ext = e.groupby(days[pos_]).sum().reindex(days).fillna(0.0)
            for depot, g in flows.groupby("depot"):
                ds = g.groupby("dato")["beloeb_dkk"].sum()
                dep_flows[depot] = ds

        # Værdipapirer flyttet ind fra anden bank tæller som indskud til markedsværdi
        for sf in led.security_flows:
            d0 = pd.Timestamp(sf["dato"])
            if d0 > days[-1]:
                continue
            px = px_at(sf["key"], sf["dato"])
            if px:
                i = min(days.searchsorted(d0), len(days) - 1)
                ext.iloc[i] += sf["antal"] * px
        twr = _twr(value_df["total"], ext)
        # Aktiv periode: fra porteføljen sidst var helt lille (fx en periode med få hundrede kroner)
        tot = value_df["total"]
        small = tot < max(5000.0, 0.02 * float(tot.iloc[-1]))
        active_start = tot.index[0]
        if small.any():
            last_small = small[small].index[-1]
            if last_small < tot.index[-1]:
                active_start = tot.index[tot.index.get_loc(last_small) + 1]
        twr = twr.where(twr.index >= active_start, 0.0)
        bench = self.benchmark(days, ext)

        perf = _perf_stats(twr[twr.index >= active_start],
                           bench["twr"][bench["twr"].index >= active_start] if bench.get("twr") is not None else None,
                           cfg.risikofri_rente)
        perf["aktiv_start"] = str(active_start.date())
        invested = float(ext.sum())
        perf.update(indskudt_netto=invested, vaerdi=float(value_df["total"].iloc[-1]),
                    gevinst_total=float(value_df["total"].iloc[-1]) - invested)

        # ---------- skat pr. år ----------
        years = sorted({d.year for d in pd.to_datetime([s["dato"] for s in led.snapshots]).date} | {TODAY.year})
        year_tax = {y: YearTax(aar=y, graense=cfg.graense(y),
                               aegtefaelle=cfg.aegtefaelle_aktieindkomst if (cfg.gift and y == TODAY.year) else 0.0)
                    for y in years}
        klass_of = {}
        for (dp, key), p in led.positions.items():
            m = info.get((dp, key), {})
            klass_of[key] = classify(p.isin, p.navn, cfg, self.abis, m.get("type"))
        frit = {d for d in {p.depot for p in led.positions.values()} if cfg.depot_type(d) == "frit"}
        ask = {d for d in {p.depot for p in led.positions.values()} | set(cash) if cfg.depot_type(d) == "ask"}

        realised_rows = []
        for r in led.realisations:
            k = klass_of.get(r.key, "aktie")
            row = dict(dato=str(r.dato), aar=r.dato.year, depot=r.depot, depot_navn=cfg.depot_navn(r.depot), key=r.key,
                       navn=r.navn, isin=r.isin, antal=r.antal, salgssum=r.salgssum_dkk, kostpris=r.kostpris_dkk,
                       gevinst=r.gevinst_dkk, nordnet=r.nordnet_resultat, nordnet_valuta=r.nordnet_resultat_valuta,
                       klasse=k, ukendt_kostpris=r.ukendt_kostpris)
            realised_rows.append(row)
            if r.depot in frit and k != "lager" and r.dato.year in year_tax:
                year_tax[r.dato.year].realiseret += r.gevinst_dkk
            if r.ukendt_kostpris:
                self.warnings.append(f"Salg af {r.navn} {r.dato}: kostprisen er ukendt, så gevinsten "
                                     f"({r.gevinst_dkk:,.0f} kr.) er formentlig for høj. Nordnet viser det samme.")

        div_rows = []
        for dv in led.dividends:
            y = (dv["betalt"] or dv["dato"]).year
            div_rows.append(dict(dato=str(dv["betalt"] or dv["dato"]), aar=y, depot=dv["depot"], key=dv["key"],
                                 depot_navn=cfg.depot_navn(dv["depot"]), navn=dv["navn"],
                                 beloeb=dv["beloeb_dkk"], skat=dv["skat_dkk"]))
            if dv["depot"] in frit and y in year_tax:
                year_tax[y].udbytte += dv["beloeb_dkk"]
                year_tax[y].udbytteskat_betalt += dv["skat_dkk"]

        # Lagerbeskattede fonde på frit depot
        trades = pd.DataFrame(led.trades)
        if not trades.empty:
            trades["dato"] = pd.to_datetime(trades["dato"])
        for (dp, key), q in qtys.items():
            if dp not in frit or klass_of.get(key) != "lager":
                continue
            for y in years:
                y0, y1 = date(y - 1, 12, 31), min(date(y, 12, 31), TODAY)
                q0 = _qty_at(q, y0)
                q1 = _qty_at(q, y1)
                tr = trades[(trades["depot"] == dp) & (trades["key"] == key) & (trades["dato"].dt.year == y)] if not trades.empty else trades
                if q0 == 0 and q1 == 0 and (tr is None or tr.empty):
                    continue
                buys = float(tr[tr["side"] == "KØB"]["beloeb_dkk"].sum()) if not tr.empty else 0.0
                sells = float(tr[tr["side"] == "SALG"]["beloeb_dkk"].sum()) if not tr.empty else 0.0
                p0 = px_at(key, y0) if q0 else 0.0
                p1 = px_at(key, y1) if q1 else 0.0
                if (q0 and p0 is None) or (q1 and p1 is None):
                    # Ingen kurs: brug realiseret gevinst som estimat
                    est = sum(r.gevinst_dkk for r in led.realisations
                              if r.depot == dp and r.key == key and r.dato.year == y)
                    year_tax[y].lager += est
                    year_tax[y].lager_estimat = True
                    continue
                year_tax[y].lager += q1 * p1 - q0 * p0 - buys + sells

        carry_forward(list(year_tax.values()))

        # Aktiesparekonto: 17 % af årets afkast
        for depot in ask:
            pool = 0.0
            vser = value_df.get(depot)
            nordnet_tax = defaultdict(float)
            for t in led.ask_tax:
                if t["depot"] == depot:
                    nordnet_tax[t["dato"].year - 1] += t["beloeb_dkk"]
            for y in years:
                if vser is None:
                    continue
                y0, y1 = pd.Timestamp(date(y - 1, 12, 31)), pd.Timestamp(min(date(y, 12, 31), TODAY))
                v0 = float(vser[vser.index <= y0].iloc[-1]) if (vser.index <= y0).any() else 0.0
                v1 = float(vser[vser.index <= y1].iloc[-1]) if (vser.index <= y1).any() else 0.0
                f = dep_flows.get(depot, pd.Series(dtype=float))
                fy = float(f[(f.index > y0) & (f.index <= y1)].sum()) if not f.empty else 0.0
                paid = sum(t["beloeb_dkk"] for t in led.ask_tax if t["depot"] == depot and t["dato"].year == y)
                afkast = v1 - v0 - fy + paid
                if v0 == 0 and v1 == 0 and fy == 0:
                    continue
                yt = year_tax[y]
                yt.ask_afkast = (yt.ask_afkast or 0.0) + afkast
                if afkast < 0:
                    pool += -afkast
                    skat = 0.0
                else:
                    use = min(pool, afkast)
                    pool -= use
                    skat = (afkast - use) * SATS_ASK
                yt.ask_skat = (yt.ask_skat or 0.0) + skat
                yt.ask_tab_fremfoert = pool
                if y in nordnet_tax:
                    yt.ask_skat_nordnet = nordnet_tax[y]

        # ---------- tab-høst for indeværende år ----------
        cur = year_tax[TODAY.year]
        cands = [dict(navn=p["navn"], isin=p["isin"], depot_navn=p["depot_navn"], antal=p["antal"],
                      vaerdi=p["vaerdi"], kostpris=p["kostpris"], urealiseret=p["urealiseret"],
                      ukendt_kostpris=p["ukendt_kostpris"], klasse=p["klasse"])
                 for p in positions if p["depot"] in frit and p["klasse"] != "lager" and not p["ukendt_kostpris"]]
        harvest = harvest_plan(cur, cands)

        # ASK: plads til indskud
        ask_info = None
        for depot in ask:
            f = flows[(flows["depot"] == depot)] if not flows.empty else flows
            net = float(f[~f["type"].isin(["SKATTEINDBETALING ASK"])]["beloeb_dkk"].sum()) if not f.empty else 0.0
            loft = cfg.ask_loft.get(TODAY.year) or max(cfg.ask_loft.values())
            vnow = float(value_df[depot].iloc[-1]) if depot in value_df else 0.0
            ask_info = dict(depot=depot, netto_indskud=net, loft=loft, plads=max(0.0, loft - net),
                            vaerdi=vnow, loft_naeste=cfg.ask_loft.get(TODAY.year + 1))

        # ---------- fordelinger ----------
        def group(field):
            d = defaultdict(float)
            for p in positions:
                d[p[field] or "Ukendt"] += p["vaerdi"]
            return sorted(([k, v] for k, v in d.items()), key=lambda x: -x[1])

        cash_now = {d: float(c.iloc[-1]) for d, c in cash.items()}
        alloc = dict(sektor=group("sektor"), land=group("land"), valuta=group("valuta"),
                     depot=group("depot_navn"), klasse=group("klasse"))
        weights = [p["vaegt"] for p in positions]
        hhi = sum(w * w for w in weights)

        # ---------- korrelation (1 år, dagligt, i DKK) ----------
        corr = None
        rets = {}
        cutoff = pd.Timestamp(TODAY - timedelta(days=365))
        for p in positions[:15]:
            s = series_dkk.get(p["key"])
            if s is not None and not s.empty and len(s[s.index >= cutoff]) > 60:
                rets[p["navn"]] = s[s.index >= cutoff].pct_change()
        if len(rets) >= 3:
            cm = pd.DataFrame(rets).dropna(how="all").corr().round(2)
            corr = dict(navne=list(cm.columns), matrix=cm.fillna(0).values.tolist())

        # ---------- udbytte ----------
        dv = pd.DataFrame(div_rows)
        div_year = []
        div_month = []
        if not dv.empty:
            dvy = dv.groupby(["aar", "depot_navn"])["beloeb"].sum().unstack(fill_value=0)
            div_year = dict(aar=[int(a) for a in dvy.index], serier={c: dvy[c].round(2).tolist() for c in dvy.columns})
            dv["md"] = pd.to_datetime(dv["dato"]).dt.month
            dm = dv[dv["aar"] >= TODAY.year - 4].groupby(["aar", "md"])["beloeb"].sum()
            div_month = [[int(a), int(m), round(float(v), 2)] for (a, m), v in dm.items()]
        fwd_div = 0.0
        for p in positions:
            if p["udbytte_yield"]:
                # yfinance angiver dividendYield i procent (0,6 = 0,6 %)
                fwd_div += p["vaerdi"] * p["udbytte_yield"] / 100

        # ---------- gebyrer ----------
        fees = defaultdict(float)
        for t in led.trades:
            fees[pd.Timestamp(t["dato"]).year] += t["kurtage"] or 0
        interest = defaultdict(float)
        for i in led.interest:
            interest[i["dato"].year] += i["beloeb_dkk"]

        # ---------- serie til graf (ugentligt før sidste år, dagligt derefter) ----------
        vs = value_df.copy()
        vs["bench"] = bench.get("value")
        vs["twr"] = ((1 + twr).cumprod() - 1).where(vs.index >= active_start)
        if bench.get("twr") is not None:
            bt = bench["twr"].reindex(vs.index).fillna(0).where(vs.index >= active_start, 0.0)
            vs["bench_twr"] = ((1 + bt).cumprod() - 1).where(vs.index >= active_start)
        vs["indskud"] = ext.cumsum()
        old = vs[vs.index < cutoff].resample("W-FRI").last()
        new = vs[vs.index >= cutoff]
        vs = pd.concat([old, new])
        hist = dict(
            dato=[d.strftime("%Y-%m-%d") for d in vs.index],
            total=_r(vs["total"]), indskud=_r(vs["indskud"]),
            depoter={cfg.depot_navn(d): _r(vs[d]) for d in value_df.columns if d != "total"},
            bench=_r(vs["bench"]) if "bench" in vs and vs["bench"].notna().any() else None,
            twr=_r(vs["twr"], 4), bench_twr=_r(vs["bench_twr"], 4) if "bench_twr" in vs else None,
        )
        dd = (1 + twr[twr.index >= active_start]).cumprod()
        drawdown = (dd / dd.cummax() - 1)
        dd_s = drawdown.reindex(vs.index, method="ffill").where(vs.index >= active_start)
        hist["drawdown"] = _r(dd_s, 4)

        # Månedlige afkast (heatmap)
        mret = (1 + twr[twr.index >= active_start]).resample("ME").prod() - 1
        monthly = [[d.year, d.month, round(float(v), 4)] for d, v in mret.items() if d.year >= TODAY.year - 6]

        insights = self.insights(positions, perf, cur, harvest, ask_info, hhi, alloc)
        analyse = self.analysis(positions)

        # ---------- daglige serier til periodevalg i dashboardet ----------
        benches = {}
        for b in cfg.benchmarks:
            px = self.bench_px(b["symbol"], days)
            if px is not None:
                benches[b["symbol"]] = dict(navn=b["navn"], px=_r(px, 4))
        self.prices.save()
        serie = dict(
            dato=[d.strftime("%Y-%m-%d") for d in days],
            total=_r(value_df["total"]), flow=_r(ext, 2),
            depoter={cfg.depot_navn(d): _r(value_df[d]) for d in value_df.columns if d != "total"},
            benchmarks=benches, aktiv_start=str(active_start.date()),
        )
        kurser = {}
        open_keys = {p["key"] for p in positions}
        for key in open_keys:
            sk = series_dkk.get(key)
            if sk is None or sk.empty:
                continue
            al = sk.reindex(days.union(sk.index)).ffill().reindex(days)
            first = al.first_valid_index()
            if first is None:
                continue
            i0 = days.get_loc(first)
            kurser[key] = dict(i0=int(i0), px=_r(al.iloc[i0:], 2))

        return dict(
            genereret=str(pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")),
            i_dag=str(TODAY), gift=cfg.gift,
            kilder=[f.name for f in self.csv_files] + [f"manuelle/{f.name}" for f in self.manual_files],
            depoter={d.id: dict(navn=d.navn, type=d.type) for d in cfg.depoter.values()},
            kontanter=cash_now,
            positioner=positions,
            total=dict(vaerdi=total_mv + sum(cash_now.values()), beholdning=total_mv,
                       kontanter=sum(cash_now.values()),
                       kostpris=sum(p["kostpris"] for p in positions),
                       urealiseret=sum(p["urealiseret"] for p in positions),
                       dag=sum(p["vaerdi"] * (p["dag_pct"] or 0) / (1 + (p["dag_pct"] or 0)) for p in positions),
                       hhi=hhi, antal=len(positions)),
            performance=perf, historik=hist, maanedsafkast=monthly,
            fordeling=alloc, korrelation=corr,
            skat=[year_tax[y].as_dict() for y in years],
            skat_i_aar=cur.as_dict(),
            hoest=harvest, ask=ask_info,
            realiseret=realised_rows, udbytte=div_rows, udbytte_aar=div_year, udbytte_md=div_month,
            udbytte_forventet=fwd_div,
            gebyrer=dict(sorted(fees.items())), renter=dict(sorted(interest.items())),
            handler=[dict(t, dato=str(pd.Timestamp(t["dato"]).date())) for t in led.trades],
            benchmark=dict(symbol=cfg.benchmark_symbol, navn=cfg.benchmark_navn,
                           vaerdi=bench.get("value").iloc[-1] if bench.get("value") is not None else None),
            indsigter=insights,
            serie=serie, kurser=kurser,
            graense_person={y: cfg.progressionsgraense.get(y, cfg.progressionsgraense[max(cfg.progressionsgraense)]) for y in sorted(set(years) | {TODAY.year + 1})},
            benchmark_valg=cfg.benchmark_symbol,
            analyse=analyse,
            advarsler=list(dict.fromkeys(self.warnings)),
        )

    def _trade_path(self, key: str, days) -> pd.Series:
        """Uden kursdata: interpolér mellem dine egne handelskurser (log-lineært)."""
        tr = sorted((t for t in self.led.trades if t["key"] == key and t["antal"]), key=lambda t: t["dato"])
        if not tr:
            return pd.Series(dtype=float)
        pts = pd.Series({pd.Timestamp(t["dato"]): abs(t["beloeb_dkk"]) / t["antal"] for t in tr})
        pts = pts[~pts.index.duplicated(keep="last")].sort_index()
        pts = pts[pts > 0]
        if pts.empty:
            return pd.Series(dtype=float)
        idx = days[(days >= pts.index[0])]
        s = np.log(pts).reindex(idx.union(pts.index)).interpolate(method="time").ffill()
        return np.exp(s).reindex(idx).dropna()

    def _anchor(self, key: str, s: pd.Series) -> pd.Series:
        """Ret historiske kurser ind efter dine egne handelskurser.

        Yahoo justerer historikken for senere split, og et ISIN kan pege på et
        andet (nyere) papir end det, du handlede. Hvor Yahoos kurs afviger mere
        end 15 % fra din faktiske handelskurs, skaleres serien, så den rammer
        handelskursen, frem til næste handel eller selskabshændelse.
        """
        if s is None or s.empty:
            return s
        tr = [t for t in self.led.trades if t["key"] == key and t["antal"]]
        if not tr:
            return s
        anchors = []
        for t in sorted(tr, key=lambda t: t["dato"]):
            yp = value_at(s, t["dato"])
            own = abs(t["beloeb_dkk"]) / t["antal"]
            if yp and own:
                anchors.append((pd.Timestamp(t["dato"]), own / yp))
        if not anchors or all(abs(f - 1) < 0.15 for _, f in anchors):
            return s
        ca = sorted(pd.Timestamp(c["dato"]) for c in self.led.corp_actions if c["key"] == key)
        factor = pd.Series(1.0, index=s.index)
        for i, (d, f) in enumerate(anchors):
            end = anchors[i + 1][0] if i + 1 < len(anchors) else None
            later_ca = [c for c in ca if c > d and (end is None or c < end)]
            stop = later_ca[0] if later_ca else end
            f_use = f if abs(f - 1) >= 0.15 else 1.0
            mask = (s.index >= d) & ((s.index < stop) if stop is not None else True)
            if i == 0:
                mask = mask | (s.index < d)
            factor[mask] = f_use
        return s * factor

    def bench_px(self, symbol: str, days) -> pd.Series | None:
        """Benchmarkens kurs i DKK pr. bankdag (forlænget med sidste kendte kurs)."""
        s = self.prices.history(symbol, self.start)
        if s.empty:
            return None
        key = f"_cur_{symbol}"
        cur = self.prices.meta.get(key)
        if not cur and not self.prices.offline:
            try:
                import yfinance as yf
                cur = yf.Ticker(symbol).fast_info.get("currency")
            except Exception:
                cur = None
        if not cur:
            cur = "DKK" if symbol.endswith(".CO") or symbol == "^OMXC25" else (
                "EUR" if symbol.endswith((".AS", ".DE", ".PA")) else "USD")
        self.prices.meta[key] = cur
        factor = 1.0
        if cur in ("GBp", "GBX"):
            cur, factor = "GBP", 0.01
        s = s * factor
        if cur != "DKK":
            fx = self.fx_series(cur)
            if fx.empty:
                return None
            fx = fx.reindex(s.index.union(fx.index)).ffill().reindex(s.index)
            s = (s * fx).dropna()
        return s.reindex(days.union(s.index)).ffill().bfill().reindex(days)

    def benchmark(self, days, ext: pd.Series) -> dict:
        """Hvad hvis hver indbetaling i stedet var gået i benchmark-indekset?"""
        px = self.bench_px(self.cfg.benchmark_symbol, days)
        if px is None:
            return {}
        units = (ext / px).cumsum()
        value = units * px
        twr = px.pct_change().fillna(0)
        return dict(value=value, twr=twr)

    def analysis(self, positions: list[dict]) -> dict:
        """Nøgletal, kurssignaler, gennemsigtig eksponering og overvågningsliste.

        Kun offentlige data fra Yahoo Finance. Intet her er en anbefaling; dashboardet
        viser signalerne og forklarer dem.
        """
        since = TODAY - timedelta(days=800)
        sig = {}
        owned = set()
        look = defaultdict(lambda: {"direkte": 0.0, "via_fonde": 0.0, "navn": None})
        for p in positions:
            m = self.prices.meta.get(p["isin"]) or {}
            sym = p.get("symbol")
            if sym:
                owned.add(sym.split(".")[0].upper())
                raw = self.prices.history(sym, self.start)
                last = float(raw.iloc[-1]) if raw is not None and not raw.empty else None
                sig[p["depot"] + "|" + p["key"]] = {**_signals(raw), **_fund(m, last)}
            top = m.get("top") or []
            if top:
                for h in top:
                    k = h["symbol"].split(".")[0].upper()
                    look[k]["via_fonde"] += p["vaerdi"] * h["pct"]
                    look[k]["navn"] = look[k]["navn"] or h["navn"]
            elif p["klasse"] == "aktie" and sym:
                k = sym.split(".")[0].upper()
                look[k]["direkte"] += p["vaerdi"]
                look[k]["navn"] = p["navn"]
        fonde_uden_data = [p["navn"] for p in positions if p["klasse"] != "aktie" and not (self.prices.meta.get(p["isin"]) or {}).get("top")]
        eksponering = sorted(({"symbol": k, **v, "i_alt": v["direkte"] + v["via_fonde"]} for k, v in look.items()),
                             key=lambda x: -x["i_alt"])[:25]
        # Overvågning: egne symboler fra config plus de største aktier i dine fonde, som du ikke ejer direkte
        cand = list(dict.fromkeys(self.cfg.overvaagning + [e["symbol"] for e in eksponering if e["direkte"] == 0 and e["via_fonde"] > 0]))
        watch = []
        for sym in cand[:30]:
            if sym.upper() in owned:
                continue
            raw, m = None, {}
            for try_sym in dict.fromkeys([sym, sym.replace(" ", "-") + ".CO", sym + ".CO"]):
                raw = self.prices.history(try_sym, since)
                if raw is not None and not raw.empty:
                    m = self.prices.watch(try_sym)
                    sym = try_sym
                    break
            if raw is None or raw.empty:
                continue
            last = float(raw.iloc[-1])
            watch.append(dict(symbol=sym, navn=m.get("longName") or m.get("shortName") or sym, valuta=m.get("currency") or m.get("valuta"),
                              sektor=SEKTOR_DA.get(m.get("sektor"), m.get("sektor")), land=LAND_DA.get(m.get("land"), m.get("land")),
                              kilde="din liste" if sym in self.cfg.overvaagning else "i dine fonde",
                              beskrivelse=(m.get("longBusinessSummary") or "")[:400], **_signals(raw), **_fund(m, last)))
        # Nyheder og stemning for aktier (ikke fonde)
        cache_p = Path(self.prices.dir) / "news.json"
        try:
            cache = json.loads(cache_p.read_text()) if cache_p.exists() else {}
        except Exception:
            cache = {}
        try:
            import yfinance as yf
        except Exception:
            yf = None
        stale = (datetime.now() - timedelta(hours=4)).isoformat()
        nyheder = {}
        targets = [(p["symbol"], p["navn"], sig.get(p["depot"] + "|" + p["key"], {})) for p in positions if p["klasse"] == "aktie" and p.get("symbol")]
        targets += [(w["symbol"], w["navn"], w) for w in watch]
        for sym, navn, row in targets:
            c = cache.get(sym)
            if (not c or c.get("hentet", "") < stale) and not self.prices.offline and yf is not None:
                c = {"hentet": datetime.now().isoformat(), "items": senti.fetch_news(yf, sym, navn)}
                cache[sym] = c
            items = (c or {}).get("items", [])
            summ = senti.summarize(items, row.get("ratings"))
            row.update({"stemning": summ["stemning"], "nyheds_stemning": summ["nyheder"], "buzz": summ["buzz"],
                        "nyheder_7d": summ["antal_7d"], "nyheder_30d": summ["antal_30d"]})
            nyheder[sym] = dict(**summ, items=items[:25], hentet=(c or {}).get("hentet"))
        try:
            cache_p.write_text(json.dumps(cache, ensure_ascii=False))
        except Exception:
            pass
        self.prices.save()
        return dict(signaler=sig, eksponering=eksponering, overvaagning=watch, fonde_uden_data=fonde_uden_data, nyheder=nyheder)

    def insights(self, positions, perf, cur: YearTax, harvest, ask_info, hhi, alloc) -> list[dict]:
        out = []
        fmt = lambda x: f"{x:,.0f}".replace(",", ".")
        pf = lambda x: f"{x*100:.1f}".replace(".", ",")
        if harvest["over_graense"] > 0:
            if harvest["plan"]:
                names = ", ".join(p["navn"] for p in harvest["plan"][:3])
                out.append(dict(emne="tab", niveau="mulighed", titel=f"Spar ca. {fmt(harvest['besparelse'])} kr. i skat",
                                tekst=f"Din aktieindkomst i år ligger {fmt(harvest['over_graense'])} kr. over "
                                      f"progressionsgrænsen. Realiseres tab i {names} inden 31. december, "
                                      f"beskattes mindre af indkomsten med 42 %."))
            else:
                out.append(dict(emne="tab", niveau="info", titel="Over progressionsgrænsen",
                                tekst=f"Du ligger {fmt(harvest['over_graense'])} kr. over grænsen, men har ingen "
                                      "urealiserede tab på frit depot at modregne."))
        elif harvest["plads_under_graense"] > 0 and harvest["gevinst_plan"]:
            room = harvest.get("plads_inkl_tab", harvest["plads_under_graense"])
            gains = sum(c["urealiseret"] for c in harvest["gevinst_kandidater"])
            neg = max(0.0, -cur.aktieindkomst)
            extra = f" De første {fmt(neg)} kr. er skattefri, fordi de modregnes i årets tab." if neg > 1 else ""
            if gains <= room:
                out.append(dict(emne="realiser", niveau="mulighed", titel=f"Realisér op til {fmt(gains)} kr. gevinst til 27 %",
                                tekst=f"Alle dine urealiserede gevinster i frit depot kan sælges i år uden at ramme 42 %."
                                      f"{extra} Sælg og køb tilbage, hvis du vil beholde aktierne."))
            else:
                out.append(dict(emne="realiser", niveau="mulighed", titel=f"{fmt(room)} kr. plads under grænsen",
                                tekst=f"Du kan realisere gevinster for dette beløb til højst 27 % i stedet for måske 42 % senere."
                                      f"{extra} Sælg og køb tilbage, hvis du vil beholde aktien."))
        if ask_info and ask_info["plads"] > 1000:
            out.append(dict(emne="ask", niveau="mulighed", titel=f"Plads til {fmt(ask_info['plads'])} kr. på aktiesparekontoen",
                            tekst="Afkast på aktiesparekontoen beskattes med 17 % i stedet for 27 til 42 %."))
        top = positions[0] if positions else None
        if top and top["vaegt"] > 0.2:
            out.append(dict(emne="koncentration", niveau="risiko", titel=f"{top['navn']} fylder {top['vaegt']*100:.0f} %",
                            tekst="Over 20 % i ét papir giver høj koncentrationsrisiko."))
        if 1 / hhi < 8 if hhi else False:
            out.append(dict(emne="spredning", niveau="risiko", titel=f"Effektivt kun {1/hhi:.1f} positioner".replace(".", ","),
                            tekst="Vægtningen svarer til en ligevægtet portefølje med så få papirer."))
        val = dict(alloc["valuta"])
        tot = sum(val.values()) or 1
        usd = val.get("USD", 0) / tot
        if usd > 0.5:
            out.append(dict(emne="valuta", niveau="info", titel=f"{usd*100:.0f} % i amerikanske dollar",
                            tekst="Valutaudsving i USD påvirker dit afkast i kroner direkte."))
        if perf.get("aarligt") is not None and perf.get("bench_aarligt") is not None:
            diff = perf["aarligt"] - perf["bench_aarligt"]
            out.append(dict(emne="marked", niveau="god" if diff >= 0 else "info",
                            titel=f"{'Slår' if diff >= 0 else 'Halter efter'} {self.cfg.benchmark_navn} med {pf(abs(diff))} procentpoint om året",
                            tekst=f"Tidsvægtet afkast {pf(perf['aarligt'])} % mod {pf(perf['bench_aarligt'])} % "
                                  f"for {self.cfg.benchmark_navn} siden start."))
        if cur.lager_estimat:
            out.append(dict(emne="lager", niveau="info", titel="Lagerbeskatning er et estimat",
                            tekst="For nogle fonde mangler årsultimo-kurser, så realiseret gevinst er brugt i stedet."))
        return out


def _signals(s: pd.Series | None) -> dict:
    """Kurssignaler i papirets egen valuta: momentum, afstand til top, trend og udsving."""
    if s is None or s.empty:
        return {}
    s = s.dropna()
    s = s[s > 0]
    if len(s) < 40:
        return {}
    last = float(s.iloc[-1])
    first = s.index.min().date()
    at = lambda d: value_at(s, TODAY - timedelta(days=d)) if first <= TODAY - timedelta(days=d) else None
    p1, p6, p12 = at(30), at(182), at(365)
    yr = s[s.index >= pd.Timestamp(TODAY - timedelta(days=365))]
    r = yr.pct_change().dropna()
    out = dict(mom12_1=(p1 / p12 - 1) if p1 and p12 else None, mom6=(last / p6 - 1) if p6 else None,
               mom1=(last / p1 - 1) if p1 else None, fra_top=last / float(yr.max()) - 1,
               over_200d=(last / float(s.iloc[-200:].mean()) - 1) if len(s) >= 200 else None,
               vol=float(r.std() * math.sqrt(252)) if len(r) > 20 else None)
    return {k: (None if v is None or not math.isfinite(v) else round(float(v), 4)) for k, v in out.items()}


def _fund(m: dict, last: float | None) -> dict:
    """Nøgletal og analytikerdata fra Yahoo Finance."""
    mc, fcf = m.get("marketCap"), m.get("freeCashflow")
    tp = lambda k: (float(m[k]) / last - 1) if m.get(k) and last else None
    exp = m.get("netExpenseRatio") or m.get("annualReportExpenseRatio")
    return dict(vaekst=m.get("revenueGrowth"), ind_vaekst=m.get("earningsGrowth"), margin=m.get("operatingMargins"),
                nettomargin=m.get("profitMargins"), bruttomargin=m.get("grossMargins"), roe=m.get("returnOnEquity"),
                gaeld=m.get("debtToEquity"), fcf_yield=(fcf / mc) if fcf and mc else None, ev_ebitda=m.get("enterpriseToEbitda"),
                pe=m.get("trailingPE"), fwd_pe=m.get("forwardPE"), anbef=m.get("recommendationKey"), anbef_mean=m.get("recommendationMean") or None,
                n_analytikere=m.get("numberOfAnalystOpinions") or None, maal_pct=tp("targetMeanPrice"), maal_lav_pct=tp("targetLowPrice"),
                maal_hoej_pct=tp("targetHighPrice"), ratings=m.get("ratings") or [], beta=m.get("beta"),
                udbytte_yield=m.get("dividendYield"), markedsvaerdi=mc, omkostning=exp)


SEKTOR_DA = {"Healthcare": "Sundhed", "Technology": "Teknologi", "Consumer Cyclical": "Forbrugsgoder",
             "Consumer Defensive": "Dagligvarer", "Financial Services": "Finans", "Industrials": "Industri",
             "Energy": "Energi", "Communication Services": "Kommunikation", "Basic Materials": "Materialer",
             "Real Estate": "Ejendomme", "Utilities": "Forsyning"}
LAND_DA = {"United States": "USA", "Denmark": "Danmark", "Sweden": "Sverige", "Norway": "Norge", "Finland": "Finland",
           "Netherlands": "Holland", "France": "Frankrig", "Germany": "Tyskland", "Taiwan": "Taiwan",
           "United Kingdom": "Storbritannien", "Switzerland": "Schweiz", "Canada": "Canada", "Ireland": "Irland"}


def _qty_at(q: pd.Series, d: date) -> float:
    s = q[q.index <= pd.Timestamp(d)]
    return float(s.iloc[-1]) if len(s) else 0.0


def _twr(value: pd.Series, flows: pd.Series) -> pd.Series:
    """Daglige tidsvægtede afkast. Pengestrømme antages at ske ved dagens start."""
    v_prev = value.shift(1)
    denom = v_prev + flows
    r = (value - denom) / denom.where(denom.abs() > 100)
    r = r.replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return r.clip(-0.5, 0.5)


def _perf_stats(twr: pd.Series, bench: pd.Series | None, rf: float) -> dict:
    out = {}
    first = twr.ne(0).idxmax() if twr.ne(0).any() else twr.index[0]
    t = twr[twr.index >= first]
    years = max((t.index[-1] - t.index[0]).days / 365.25, 1e-9)
    growth = float((1 + t).prod())
    out["samlet"] = growth - 1
    out["aarligt"] = growth ** (1 / years) - 1 if years > 0.5 else None
    out["volatilitet"] = float(t.std() * math.sqrt(252))
    dd = (1 + t).cumprod()
    out["max_drawdown"] = float((dd / dd.cummax() - 1).min())
    out["sharpe"] = ((out["aarligt"] or 0) - rf) / out["volatilitet"] if out["volatilitet"] else None
    for label, days_ in (("1m", 30), ("3m", 91), ("ytd", None), ("1aar", 365), ("3aar", 1095)):
        start = pd.Timestamp(date(TODAY.year, 1, 1)) if days_ is None else pd.Timestamp(TODAY - timedelta(days=days_))
        out[f"afkast_{label}"] = float((1 + t[t.index >= start]).prod() - 1)
    if bench is not None:
        b = bench.reindex(t.index).fillna(0)
        bg = float((1 + b).prod())
        out["bench_samlet"] = bg - 1
        out["bench_aarligt"] = bg ** (1 / years) - 1 if years > 0.5 else None
        last = t[t.index >= pd.Timestamp(TODAY - timedelta(days=730))]
        bl = b.reindex(last.index)
        var = float(bl.var())
        out["beta"] = float(last.cov(bl) / var) if var else None
        for label, days_ in (("1m", 30), ("3m", 91), ("ytd", None), ("1aar", 365), ("3aar", 1095)):
            start = pd.Timestamp(date(TODAY.year, 1, 1)) if days_ is None else pd.Timestamp(TODAY - timedelta(days=days_))
            out[f"bench_{label}"] = float((1 + b[b.index >= start]).prod() - 1)
    return out


def _r(s: pd.Series, nd: int = 0) -> list:
    return [None if (v is None or (isinstance(v, float) and math.isnan(v))) else round(float(v), nd) for v in s.values]


_COUNTRIES = {"DK": "Danmark", "US": "USA", "SE": "Sverige", "NO": "Norge", "FI": "Finland", "DE": "Tyskland",
              "FR": "Frankrig", "NL": "Holland", "GB": "Storbritannien", "IE": "Irland (fond)", "LU": "Luxembourg (fond)",
              "CA": "Canada", "FO": "Færøerne", "BM": "Bermuda", "CH": "Schweiz"}


def _country_from_isin(isin: str) -> str:
    return _COUNTRIES.get((isin or "")[:2], (isin or "??")[:2])
