"""Dansk beskatning af frit depot og aktiesparekonto (vejledende).

Frit depot (aktieindkomst):
  * Aktier og udloddende fonde: realisationsbeskatning, gennemsnitsmetoden.
  * Akkumulerende fonde/ETF'er på ABIS-listen: lagerbeskatning, dvs. årets
    værdiændring beskattes, også selvom intet er solgt.
  * Udbytter er aktieindkomst (udbytteskat trukket i kilden er forskud/kredit).
  * 27 % op til progressionsgrænsen, 42 % over. Ægtepar: dobbelt grænse.
  * Negativ aktieindkomst fremføres (eller overføres til ægtefælle).
Aktiesparekonto: 17 % lagerbeskatning af hele kontoens afkast, tab fremføres.

Det her er et beregningsværktøj, ikke skatterådgivning. Tjek altid tallene
mod årsopgørelsen og forskudsopgørelsen på skat.dk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import SATS_ASK, SATS_HOEJ, SATS_LAV, Config

LAGER_HINTS = re.compile(
    r"\b(ETF|UCITS|Acc|Akk|Fund|Fonde?n?|Index|Indeks|XACT|One|Global Plus|SICAV|Invest|KL)\b",
    re.IGNORECASE,
)


def classify(isin: str, navn: str, cfg: Config, abis: set[str] | None = None, yahoo_type: str | None = None) -> str:
    """Returnér 'aktie', 'udloddende' eller 'lager'."""
    if isin in cfg.klassifikation:
        return cfg.klassifikation[isin]
    n = navn or ""
    is_fund = bool(LAGER_HINTS.search(n)) or (yahoo_type or "").upper() in ("ETF", "MUTUALFUND")
    # Danske udloddende investeringsforeninger ender typisk på " d" (fx "KL DKK d")
    if isin.startswith("DK") and is_fund and re.search(r"\bd$", n.strip()):
        return "udloddende"
    if abis is not None and isin in abis:
        return "lager"
    if is_fund:
        return "lager"
    return "aktie"


def progressive_tax(income: float, limit: float) -> float:
    if income <= 0:
        return 0.0
    low = min(income, limit)
    high = max(0.0, income - limit)
    return low * SATS_LAV + high * SATS_HOEJ


@dataclass
class YearTax:
    aar: int
    realiseret: float = 0.0
    udbytte: float = 0.0
    udbytteskat_betalt: float = 0.0
    lager: float = 0.0
    lager_estimat: bool = False
    fremfoert_tab_brugt: float = 0.0
    fremfoert_tab_ud: float = 0.0
    graense: float = 0.0
    aegtefaelle: float = 0.0
    # ASK
    ask_afkast: float | None = None
    ask_tab_fremfoert: float = 0.0
    ask_skat: float | None = None
    ask_skat_nordnet: float | None = None

    @property
    def aktieindkomst(self) -> float:
        return self.realiseret + self.udbytte + self.lager

    @property
    def skattepligtig(self) -> float:
        return max(0.0, self.aktieindkomst - self.fremfoert_tab_brugt)

    @property
    def skat(self) -> float:
        """Skat af egen aktieindkomst. Ved ægtepar beregnes grænsen samlet."""
        if self.aegtefaelle:
            total = self.skattepligtig + max(0.0, self.aegtefaelle)
            share = self.skattepligtig / total if total else 0.0
            return progressive_tax(total, self.graense) * share
        return progressive_tax(self.skattepligtig, self.graense)

    @property
    def rest_under_graense(self) -> float:
        return self.graense - self.skattepligtig - max(0.0, self.aegtefaelle)

    def as_dict(self) -> dict:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__}
        d.update(aktieindkomst=self.aktieindkomst, skattepligtig=self.skattepligtig, skat=self.skat,
                 rest_under_graense=self.rest_under_graense,
                 marginal=SATS_HOEJ if self.rest_under_graense < 0 else SATS_LAV)
        return d


def carry_forward(years: list[YearTax]) -> None:
    """Fremfør negativ aktieindkomst kronologisk (forenklet: ingen overførsel til ægtefælle)."""
    pool = 0.0
    for y in sorted(years, key=lambda y: y.aar):
        ai = y.aktieindkomst
        if ai < 0:
            pool += -ai
            y.fremfoert_tab_brugt = 0.0
        else:
            use = min(pool, ai)
            y.fremfoert_tab_brugt = use
            pool -= use
        y.fremfoert_tab_ud = pool


def harvest_plan(current: YearTax, candidates: list[dict]) -> dict:
    """Foreslå tabsrealisering, der bringer aktieindkomsten ned mod grænsen.

    candidates: [{'navn', 'urealiseret' (negativ = tab), ...}] for papirer
    med realisationsbeskatning på frit depot.
    """
    over = -current.rest_under_graense  # kr. over grænsen (positiv = over)
    losses = sorted([c for c in candidates if c["urealiseret"] < -1], key=lambda c: c["urealiseret"])
    gains = sorted([c for c in candidates if c["urealiseret"] > 1], key=lambda c: -c["urealiseret"])
    base_tax = current.skat
    plan, used = [], 0.0
    if over > 0:
        remaining = over
        for c in losses:
            if remaining <= 0:
                break
            # Med gennemsnitsmetoden realiserer et delsalg en forholdsmæssig del af tabet
            take = min(-c["urealiseret"], remaining)
            andel = take / -c["urealiseret"]
            plan.append({**c, "realiser": take, "andel": andel,
                         "antal_saelg": c.get("antal", 0) * andel})
            used += take
            remaining -= take
    # Skat efter plan
    import copy

    after = copy.copy(current)
    after.realiseret = current.realiseret - used
    saving = base_tax - after.skat
    # Gevinst-høst: plads under grænsen der kan udnyttes til 27 %
    # Negativ aktieindkomst giver ekstra plads: de første kroner gevinst modregnes i tabet
    room = max(0.0, current.rest_under_graense) + max(0.0, -current.aktieindkomst)
    gain_plan, r = [], room
    if room > 0:
        for c in gains:
            if r <= 0:
                break
            take = min(c["urealiseret"], r)
            andel = take / c["urealiseret"]
            gain_plan.append({**c, "realiser": take, "andel": andel,
                              "antal_saelg": c.get("antal", 0) * andel})
            r -= take
    return dict(
        over_graense=over,
        tab_kandidater=losses,
        gevinst_kandidater=gains,
        plan=plan,
        tab_realiseret=used,
        plads_inkl_tab=room,
        skat_foer=base_tax,
        skat_efter=after.skat,
        besparelse=saving,
        plads_under_graense=room,
        gevinst_plan=gain_plan,
        ekstra_skat_hvis_over=0.15,
    )
