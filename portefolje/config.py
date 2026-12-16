"""Indstillinger fra config.toml (personlige, ligger ikke i git) med fornuftige standarder."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# Progressionsgrænse for aktieindkomst pr. person (kr.). Fordobles for ægtepar.
# Kilde: Skatteministeriet / skat.dk. 2027 er gældende lov pr. dec. 2026; en
# skatteaftale vil hæve den til 95.000 kr. Ret i config.toml, når den er vedtaget.
PROGRESSIONSGRAENSE = {
    2014: 48300, 2015: 49200, 2016: 50600, 2017: 51700, 2018: 52900, 2019: 54000,
    2020: 55300, 2021: 56500, 2022: 57200, 2023: 58900, 2024: 61000, 2025: 67500,
    2026: 79400, 2027: 89600,
}
SATS_LAV = 0.27
SATS_HOEJ = 0.42
SATS_ASK = 0.17
# Indskudsloft på aktiesparekonto (kr.)
ASK_LOFT = {2019: 50000, 2020: 51100, 2021: 102700, 2022: 103500, 2023: 106600,
            2024: 135900, 2025: 166200, 2026: 174200, 2027: 257300}


@dataclass
class Depot:
    id: str
    navn: str
    type: str  # "frit" eller "ask"


@dataclass
class Config:
    gift: bool = False
    aegtefaelle_aktieindkomst: float = 0.0
    depoter: dict[str, Depot] = field(default_factory=dict)
    progressionsgraense: dict[int, float] = field(default_factory=lambda: dict(PROGRESSIONSGRAENSE))
    ask_loft: dict[int, float] = field(default_factory=lambda: dict(ASK_LOFT))
    kostpris: dict = field(default_factory=dict)
    symboler: dict[str, str] = field(default_factory=dict)
    kurser: dict[str, dict] = field(default_factory=dict)
    klassifikation: dict[str, str] = field(default_factory=dict)
    benchmark_symbol: str = "IWDA.AS"
    benchmark_navn: str = "MSCI World"
    risikofri_rente: float = 0.02
    overvaagning: list[str] = field(default_factory=list)
    benchmarks: list[dict] = field(default_factory=lambda: [
        {"symbol": "IWDA.AS", "navn": "MSCI World"},
        {"symbol": "CSPX.L", "navn": "S&P 500"},
        {"symbol": "CNDX.L", "navn": "Nasdaq 100"},
        {"symbol": "^OMXC25", "navn": "OMXC25 (kursindeks)"},
        {"symbol": "EMIM.AS", "navn": "Emerging Markets"},
    ])
    data_dir: Path = Path("data")

    def depot_type(self, depot: str) -> str:
        d = self.depoter.get(depot)
        return d.type if d else "frit"

    def depot_navn(self, depot: str) -> str:
        d = self.depoter.get(depot)
        return d.navn if d else f"Depot {depot}"

    def graense(self, year: int) -> float:
        if year in self.progressionsgraense:
            g = self.progressionsgraense[year]
        else:
            g = self.progressionsgraense[max(self.progressionsgraense)]
        return g * (2 if self.gift else 1)


def load_config(path: str | Path = "config.toml") -> Config:
    path = Path(path)
    cfg = Config()
    if not path.exists():
        return cfg
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    person = raw.get("person", {})
    cfg.gift = bool(person.get("gift", False))
    cfg.aegtefaelle_aktieindkomst = float(person.get("aegtefaelle_aktieindkomst", 0))
    for did, d in raw.get("depoter", {}).items():
        cfg.depoter[str(did)] = Depot(id=str(did), navn=d.get("navn", f"Depot {did}"),
                                      type=d.get("type", "frit").lower())
    skat = raw.get("skat", {})
    for y, v in skat.get("progressionsgraense", {}).items():
        cfg.progressionsgraense[int(y)] = float(v)
    for y, v in skat.get("ask_loft", {}).items():
        cfg.ask_loft[int(y)] = float(v)
    cfg.kostpris = {str(k): float(v) for k, v in raw.get("kostpris", {}).items()}
    cfg.symboler = {str(k): str(v) for k, v in raw.get("symboler", {}).items()}
    cfg.kurser = {str(k): v for k, v in raw.get("kurser", {}).items()}
    cfg.klassifikation = {str(k): str(v) for k, v in raw.get("klassifikation", {}).items()}
    b = raw.get("benchmark", {})
    cfg.benchmark_symbol = b.get("symbol", cfg.benchmark_symbol)
    cfg.benchmark_navn = b.get("navn", cfg.benchmark_navn)
    if "liste" in b:
        cfg.benchmarks = [{"symbol": x["symbol"], "navn": x.get("navn", x["symbol"])} for x in b["liste"]]
    if not any(x["symbol"] == cfg.benchmark_symbol for x in cfg.benchmarks):
        cfg.benchmarks.insert(0, {"symbol": cfg.benchmark_symbol, "navn": cfg.benchmark_navn})
    cfg.risikofri_rente = float(raw.get("analyse", {}).get("risikofri_rente", cfg.risikofri_rente))
    cfg.overvaagning = [str(x) for x in raw.get("overvaagning", {}).get("symboler", [])]
    cfg.data_dir = Path(raw.get("data_dir", "data"))
    return cfg
