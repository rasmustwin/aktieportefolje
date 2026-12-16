"""Beholdninger og realiserede gevinster efter gennemsnitsmetoden, i DKK.

Hvert værdipapir følges pr. depot. Købspriser regnes i DKK inkl. kurtage
(Nordnets "Beløb"), fordi dansk skat opgøres i DKK på handelsdagen.
Selskabshændelser (split, ombytning, fusion, tegningsretter) står i
eksporten som et "ud"-ben og et "ind"-ben med samme tekst og dato. Vi flytter
anskaffelsessummen fra ud-benet til ind-benet.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

BUY = {"KØBT"}
SELL = {"SOLGT"}
DIVIDEND = {"UDBYTTE"}
DIVIDEND_TAX = {"UDBYTTESKAT"}
DEPOSIT = {"INDBETALING", "INDSÆTTELSE"}
WITHDRAWAL = {"HÆVNING"}
INTEREST = {"DEPOTRENTE", "OVERBELÅNINGSRENTE", "RENTE"}
ASK_TAX = {"AFKASTSKAT ASK"}
ASK_TAX_TRANSFER = {"SKATTEINDBETALING ASK"}
CASH_ONLY = {"TEGNING LIKVID"}

OUT_MARKERS = ("OVERF", "UDTRÆK", "RENSNING")
IN_MARKERS = ("INDLÆG",)


def _is_out(t: str) -> bool:
    return any(m in t for m in OUT_MARKERS) and "INDLÆG" not in t


def _is_in(t: str) -> bool:
    return any(m in t for m in IN_MARKERS)


def key_of(row) -> str:
    return row["isin"] if row["isin"] else f"NAVN:{row['navn']}"


@dataclass
class Position:
    depot: str
    key: str
    navn: str
    isin: str
    antal: float = 0.0
    kostpris_dkk: float = 0.0  # samlet anskaffelsessum
    ukendt_kostpris: bool = False  # fx aktier overført fra anden bank uden kostpris
    valuta: str = ""
    sidste_kurs: float | None = None  # seneste handelskurs i papirets valuta
    sidste_handel: date | None = None

    @property
    def gns_kostpris(self) -> float:
        return self.kostpris_dkk / self.antal if self.antal else 0.0


@dataclass
class Realisation:
    depot: str
    key: str
    navn: str
    isin: str
    dato: date
    antal: float
    salgssum_dkk: float
    kostpris_dkk: float
    nordnet_resultat: float | None
    nordnet_resultat_valuta: str
    ukendt_kostpris: bool

    @property
    def gevinst_dkk(self) -> float:
        return self.salgssum_dkk - self.kostpris_dkk


@dataclass
class Ledger:
    positions: dict[tuple[str, str], Position] = field(default_factory=dict)
    realisations: list[Realisation] = field(default_factory=list)
    dividends: list[dict] = field(default_factory=list)
    cashflows: list[dict] = field(default_factory=list)
    interest: list[dict] = field(default_factory=list)
    ask_tax: list[dict] = field(default_factory=list)
    cash: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    snapshots: list[dict] = field(default_factory=list)  # beholdning efter hver ændring
    saldo: list[dict] = field(default_factory=list)  # kontantsaldo over tid
    security_flows: list[dict] = field(default_factory=list)  # værdipapirer flyttet ind/ud udefra
    corp_actions: list[dict] = field(default_factory=list)  # (depot, key, dato) for selskabshændelser

    def snap(self, p: "Position", d) -> None:
        self.snapshots.append(dict(depot=p.depot, key=p.key, dato=d, antal=p.antal,
                                   kostpris_dkk=p.kostpris_dkk))

    def pos(self, depot: str, key: str, navn: str = "", isin: str = "") -> Position:
        k = (depot, key)
        if k not in self.positions:
            self.positions[k] = Position(depot=depot, key=key, navn=navn, isin=isin)
        p = self.positions[k]
        if navn:
            p.navn = navn
        return p

    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.antal > 1e-9]


def _dkk(row) -> float:
    """Beløb i DKK. Nordnets "Beløb" står i kontoens valuta (normalt DKK)."""
    amount = row["beloeb"] or 0.0
    cur = row["beloeb_valuta"]
    if cur and cur != "DKK" and row["vekslingskurs"]:
        amount *= row["vekslingskurs"]
    return float(amount)


def build_ledger(df: pd.DataFrame, cost_overrides: dict | None = None) -> Ledger:
    """Gennemløb alle transaktioner kronologisk.

    cost_overrides: {(depot, isin): samlet_kostpris_dkk} eller {isin: ...} for
    beholdninger, der er flyttet ind uden kostpris (fx fra Computershare).
    """
    cost_overrides = cost_overrides or {}
    led = Ledger()

    # Gruppér selskabshændelser: (depot, bogføringsdag, tekst) -> rækker
    groups: dict[tuple, list] = defaultdict(list)
    for idx, row in df.iterrows():
        t = row["type"]
        if t in BUY | SELL | DIVIDEND | DIVIDEND_TAX | DEPOSIT | WITHDRAWAL | INTEREST | ASK_TAX | ASK_TAX_TRANSFER | CASH_ONLY:
            continue
        if _is_in(t) or _is_out(t):
            groups[(row["depot"], row["bogfoeringsdag"], row["tekst"])].append(idx)
    handled: set[int] = set()

    def apply_group(idxs: list[int]):
        outs = [i for i in idxs if _is_out(df.at[i, "type"])]
        ins = [i for i in idxs if _is_in(df.at[i, "type"])]
        moved_cost = 0.0
        unknown = False
        for i in outs:
            r = df.loc[i]
            p = led.pos(r["depot"], key_of(r), r["navn"], r["isin"])
            qty = r["antal"] or 0.0
            if p.antal > 1e-9:
                share = min(qty / p.antal, 1.0)
                c = p.kostpris_dkk * share
                p.kostpris_dkk -= c
                moved_cost += c
                unknown |= p.ukendt_kostpris
            p.antal -= qty
            if abs(p.antal) < 1e-9:
                p.antal = 0.0
                p.kostpris_dkk = 0.0
            _check_total(led, p, r)
        total_in_qty = sum((df.at[i, "antal"] or 0.0) for i in ins) or 1.0
        for i in ins:
            r = df.loc[i]
            p = led.pos(r["depot"], key_of(r), r["navn"], r["isin"])
            qty = r["antal"] or 0.0
            if outs and moved_cost > 0:
                c = moved_cost * qty / total_in_qty
            elif pd.notna(r["indkoebsvaerdi"]) and r["indkoebsvaerdi"]:
                c = float(r["indkoebsvaerdi"])
                if r["indkoebsvaerdi_valuta"] and r["indkoebsvaerdi_valuta"] != "DKK" and r["vekslingskurs"]:
                    c *= r["vekslingskurs"]
            else:
                c = 0.0
                ov = cost_overrides.get((r["depot"], r["isin"])) or cost_overrides.get(r["isin"])
                if ov is not None:
                    c = float(ov)
                elif not outs and not _is_zero_value_right(r):
                    p.ukendt_kostpris = True
                    led.warnings.append(
                        f"{r['navn']} ({r['isin'] or 'uden ISIN'}): {qty:g} stk. flyttet ind "
                        f"{r['bogfoeringsdag']} uden kostpris ({r['tekst']}). "
                        "Angiv den rigtige anskaffelsessum i config.toml, ellers bliver gevinsten for høj."
                    )
            if unknown:
                p.ukendt_kostpris = True
            if not outs and not _is_zero_value_right(r):
                led.security_flows.append(dict(depot=r["depot"], key=p.key, dato=r["handelsdag"] or r["bogfoeringsdag"], antal=qty))
            if outs:  # split/ombytning: Yahoo-historik er justeret herfra
                led.corp_actions.append(dict(depot=r["depot"], key=p.key, dato=r["handelsdag"] or r["bogfoeringsdag"]))
            p.antal += qty
            p.kostpris_dkk += c
            _check_total(led, p, r)

    for idx, row in df.iterrows():
        t = row["type"]
        depot = row["depot"]
        d = row["handelsdag"] or row["bogfoeringsdag"]
        if t in BUY:
            p = led.pos(depot, key_of(row), row["navn"], row["isin"])
            cost = -_dkk(row)
            p.antal += row["antal"]
            p.kostpris_dkk += cost
            p.valuta = row["indkoebsvaerdi_valuta"] or row["resultat_valuta"] or p.valuta
            p.sidste_kurs, p.sidste_handel = row["kurs"], d
            led.trades.append(dict(depot=depot, key=p.key, navn=p.navn, dato=d, side="KØB",
                                   antal=row["antal"], kurs=row["kurs"], beloeb_dkk=cost,
                                   kurtage=row["kurtage"] or 0.0))
            _check_total(led, p, row)
        elif t in SELL:
            p = led.pos(depot, key_of(row), row["navn"], row["isin"])
            qty = row["antal"]
            proceeds = _dkk(row)
            if p.antal < qty - 1e-6:
                led.warnings.append(
                    f"{row['navn']}: salg af {qty:g} stk. {d}, men beholdningen var kun {p.antal:g}. "
                    "Mangler der en ældre eksport?"
                )
            share = min(qty / p.antal, 1.0) if p.antal > 1e-9 else 0.0
            cost = p.kostpris_dkk * share
            led.realisations.append(Realisation(
                depot=depot, key=p.key, navn=p.navn, isin=p.isin, dato=d, antal=qty,
                salgssum_dkk=proceeds, kostpris_dkk=cost,
                nordnet_resultat=row["resultat"], nordnet_resultat_valuta=row["resultat_valuta"],
                ukendt_kostpris=p.ukendt_kostpris,
            ))
            p.antal -= qty
            p.kostpris_dkk -= cost
            if p.antal < 1e-6:
                p.antal, p.kostpris_dkk = 0.0, 0.0
            p.valuta = row["resultat_valuta"] or p.valuta
            p.sidste_kurs, p.sidste_handel = row["kurs"], d
            led.trades.append(dict(depot=depot, key=p.key, navn=p.navn, dato=d, side="SALG",
                                   antal=qty, kurs=row["kurs"], beloeb_dkk=proceeds,
                                   kurtage=row["kurtage"] or 0.0))
            _check_total(led, p, row)
        elif t in DIVIDEND:
            led.dividends.append(dict(depot=depot, key=key_of(row), navn=row["navn"], dato=d,
                                      betalt=row["bogfoeringsdag"], beloeb_dkk=_dkk(row), skat_dkk=0.0))
        elif t in DIVIDEND_TAX:
            led.dividends.append(dict(depot=depot, key=key_of(row), navn=row["navn"], dato=d,
                                      betalt=row["bogfoeringsdag"], beloeb_dkk=0.0, skat_dkk=-_dkk(row)))
        elif t in DEPOSIT | WITHDRAWAL:
            internal = "internal" in (row["tekst"] or "").lower()
            led.cashflows.append(dict(depot=depot, dato=row["bogfoeringsdag"], beloeb_dkk=_dkk(row),
                                      intern=internal, type=t))
        elif t in ASK_TAX_TRANSFER:
            led.cashflows.append(dict(depot=depot, dato=row["bogfoeringsdag"], beloeb_dkk=_dkk(row),
                                      intern=True, type=t))
        elif t in INTEREST:
            led.interest.append(dict(depot=depot, dato=row["bogfoeringsdag"], beloeb_dkk=_dkk(row), type=t))
        elif t in ASK_TAX:
            led.ask_tax.append(dict(depot=depot, dato=row["bogfoeringsdag"], beloeb_dkk=-_dkk(row)))
        elif t in CASH_ONLY:
            pass
        elif idx in handled:
            pass
        else:
            k = (row["depot"], row["bogfoeringsdag"], row["tekst"])
            if k in groups:
                idxs = groups.pop(k)
                handled.update(idxs)
                apply_group(idxs)
            else:
                led.warnings.append(f"Ukendt transaktionstype '{t}' ({row['navn']}, {d}) blev sprunget over.")

    # Kontantsaldo over tid og seneste saldo pr. depot
    for depot, g in df[~df["type"].map(lambda t: _is_in(t) or _is_out(t))].groupby("depot"):
        # Kun rækker der flytter penge har en meningsfuld saldo (ombytninger o.l. står med 0)
        cashy = g["beloeb"].fillna(0).ne(0) | g["type"].isin(BUY | SELL | DEPOSIT | WITHDRAWAL)
        g = g[cashy & ~g["type"].isin(CASH_ONLY)]
        for _, r in g.dropna(subset=["saldo"]).iterrows():
            led.saldo.append(dict(depot=depot, dato=r["bogfoeringsdag"], id=r["id"], saldo=float(r["saldo"])))
        g = g.dropna(subset=["saldo"])
        if len(g):
            g = g.assign(_id=pd.to_numeric(g["id"], errors="coerce")).sort_values(["bogfoeringsdag", "_id"])
            led.cash[depot] = float(g["saldo"].iloc[-1])
    return led


def _is_zero_value_right(r) -> bool:
    t = (r["type"] or "") + " " + (r["navn"] or "") + " " + (r["tekst"] or "")
    t = t.lower()
    return any(w in t for w in ("ret", "voting right", "fission", "tild."))


def _check_total(led: Ledger, p: Position, row) -> None:
    """Gem øjebliksbillede og sammenlign med Nordnets 'Totalt antal'."""
    led.snap(p, row["handelsdag"] or row["bogfoeringsdag"])
    tot = row["totalt_antal"]
    if pd.isna(tot) or row["type"] in DIVIDEND | DIVIDEND_TAX:
        return
    # Nordnet sætter ofte 0 på ud-ben; kun tjek når tallet er positivt
    if tot > 0 and abs(tot - p.antal) > 1e-3:
        led.warnings.append(
            f"Kontrol: {p.navn} har {p.antal:g} stk. efter {row['type']} {row['handelsdag']}, "
            f"Nordnet siger {tot:g}."
        )
