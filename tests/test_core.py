"""Tests på syntetiske data (ingen rigtige kontodata i repoet)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from portefolje.config import Config, Depot
from portefolje.ledger import build_ledger
from portefolje.nordnet_csv import load_exports
from portefolje.tax import YearTax, carry_forward, classify, harvest_plan, progressive_tax

HEADER = ("Id\tBogføringsdag\tHandelsdag\tValørdag\tDepot\tTransaktionstype\tVærdipapirer\tISIN\tAntal\tKurs\tRente\t"
          "Samlede afgifter\tValuta\tBeløb\tValuta\tIndkøbsværdi\tValuta\tResultat\tValuta\tTotalt antal\tSaldo\t"
          "Vekslingskurs\tTransaktionstekst\tMakuleringsdato\tNotanummer\tVerifikationsnummer\tKurtage\tValuta\t"
          "Middelkurs\tOprindelig rente")


def row(id_, dato, typ, navn="", isin="", antal="", kurs="", beloeb="", total="", saldo="", tekst="", indk="", res=""):
    f = [str(id_), dato, dato, dato, "111", typ, navn, isin, antal, kurs, "", "", "DKK", beloeb, "DKK",
         indk, "DKK" if indk else "", res, "DKK" if res else "", total, saldo, "", tekst, "", "", "", "", "", "", ""]
    return "\t".join(f)


@pytest.fixture
def export(tmp_path: Path) -> Path:
    rows = [
        row(1, "2024-01-02", "INDBETALING", beloeb="10000", saldo="10000"),
        row(2, "2024-01-03", "KØBT", "Test A/S", "DK0000000001", "10", "100", "-1000", "10", "9000"),
        row(3, "2024-02-01", "KØBT", "Test A/S", "DK0000000001", "10", "200", "-2000", "20", "7000"),
        row(4, "2024-03-01", "SOLGT", "Test A/S", "DK0000000001", "5", "300", "1500", "15", "8500", res="750"),
        row(5, "2024-04-01", "UDBYTTE", "Test A/S", "DK0000000001", "15", "10", "150", saldo="8650"),
        row(6, "2024-04-01", "UDBYTTESKAT", "Test A/S", "DK0000000001", "15", "0", "-40,5", saldo="8609,5"),
        # Split 1:2 med nyt ISIN
        row(7, "2024-05-01", "SPLIT UDTRÆK VP", "Test A/S", "DK0000000001", "15", "0", "0", "0", tekst="Split 1 til 2"),
        row(8, "2024-05-01", "SPLIT INDLÆG VP", "Test A/S NY", "DK0000000002", "30", "", "0", "30", tekst="Split 1 til 2"),
        row(9, "2024-06-01", "SOLGT", "Test A/S NY", "DK0000000002", "30", "80", "2400", "0", "11009,5"),
        # Annulleret postering skal ignoreres
        "\t".join(row(10, "2024-06-02", "INDBETALING", beloeb="999", saldo="0").split("\t")[:23] + ["2024-06-03"] + [""] * 6),
    ]
    p = tmp_path / "eksport.csv"
    p.write_text(HEADER + "\r\n" + "\r\n".join(rows) + "\r\n", encoding="utf-16")
    return p


def test_parse_and_average_method(export):
    df = load_exports([export])
    assert len(df) == 9  # annulleret række fjernet
    led = build_ledger(df)
    r1, r2 = led.realisations
    # Gennemsnitlig kostpris (1000+2000)/20 = 150 pr. stk.
    assert r1.kostpris_dkk == pytest.approx(750)
    assert r1.gevinst_dkk == pytest.approx(750)
    # Split flytter kostprisen (15*150 = 2250) over på 30 nye aktier
    assert r2.kostpris_dkk == pytest.approx(2250)
    assert r2.gevinst_dkk == pytest.approx(150)
    assert not led.open_positions()
    assert sum(d["beloeb_dkk"] for d in led.dividends) == pytest.approx(150)
    assert led.cash["111"] == pytest.approx(11009.5)
    assert not [w for w in led.warnings if "Kontrol" in w]


def test_progressive_tax_and_spouse():
    assert progressive_tax(50000, 79400) == pytest.approx(13500)
    assert progressive_tax(100000, 79400) == pytest.approx(79400 * 0.27 + 20600 * 0.42)
    y = YearTax(aar=2026, realiseret=100000, graense=158800)
    assert y.skat == pytest.approx(27000)
    y2 = YearTax(aar=2026, realiseret=100000, graense=158800, aegtefaelle=100000)
    # Samlet 200.000: 158.800 * 27 % + 41.200 * 42 %, halvdelen er din
    assert y2.skat == pytest.approx((158800 * 0.27 + 41200 * 0.42) / 2)


def test_carry_forward():
    ys = [YearTax(aar=2024, realiseret=-10000), YearTax(aar=2025, realiseret=6000), YearTax(aar=2026, realiseret=6000)]
    carry_forward(ys)
    assert ys[1].fremfoert_tab_brugt == 6000 and ys[1].skattepligtig == 0
    assert ys[2].fremfoert_tab_brugt == 4000 and ys[2].skattepligtig == 2000


def test_harvest_targets_limit():
    cur = YearTax(aar=2026, realiseret=100000, graense=79400)
    cands = [dict(navn="Taber", urealiseret=-30000, antal=100), dict(navn="Vinder", urealiseret=5000, antal=10)]
    h = harvest_plan(cur, cands)
    assert h["over_graense"] == pytest.approx(20600)
    assert h["plan"][0]["realiser"] == pytest.approx(20600)
    assert h["plan"][0]["antal_saelg"] == pytest.approx(100 * 20600 / 30000)
    assert h["besparelse"] == pytest.approx(20600 * 0.42)


def test_classification():
    cfg = Config()
    assert classify("IE00B4L5Y983", "iShares Core MSCI World UCITS ETF USD (Acc)", cfg) == "lager"
    assert classify("DK0010266238", "Danske Invest Danmark Indeks KL DKK d", cfg) == "udloddende"
    assert classify("US0311621009", "Amgen", cfg) == "aktie"
    cfg.klassifikation["US0311621009"] = "lager"
    assert classify("US0311621009", "Amgen", cfg) == "lager"


def test_code_is_read_only():
    """Sikkerhed: koden må ikke indeholde handels- eller skrivekald mod Nordnet."""
    src = "\n".join(p.read_text(encoding="utf-8") for p in Path(__file__).parents[1].joinpath("portefolje").glob("*.py"))
    assert "nordnet.dk/api" not in src and "public.nordnet" not in src
    assert not re.search(r"\.(post|put|delete|patch)\(", src)
    assert "/orders" not in src


def test_signals_momentum_and_drawdown():
    import pandas as pd
    from datetime import timedelta
    from portefolje.engine import TODAY, _signals

    idx = pd.date_range(TODAY - timedelta(days=500), TODAY, freq="D")
    s = pd.Series([100 + i * 0.1 for i in range(len(idx))], index=idx)
    sig = _signals(s)
    assert sig["mom12_1"] > 0 and sig["mom6"] > 0
    assert sig["fra_top"] == 0.0
    assert sig["over_200d"] > 0
    assert _signals(pd.Series(dtype=float)) == {}


def test_sentiment_lexicon():
    from portefolje.sentiment import score_text, summarize
    assert score_text("Analyst upgrades Tesla after earnings beat") > 0.3
    assert score_text("Shares plunge after FDA rejects drug, company cuts guidance") < -0.3
    assert score_text("Company did not miss estimates") > 0
    s = summarize([], [])
    assert s["stemning"] is None and s["antal_7d"] == 0


def _manual(tmp_path: Path, lines: list[str]) -> Path:
    p = tmp_path / "manuelle.csv"
    p.write_text("dato,depot,type,navn,isin,antal,kurs,valuta,beloeb_dkk,symbol,kilde\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_manual_transactions_add_trades_and_cash(tmp_path):
    exp = tmp_path / "e.csv"
    exp.write_text(HEADER + "\r\n" + "\r\n".join([
        row(1, "2024-01-02", "INDBETALING", beloeb="10000", saldo="10000"),
        row(2, "2024-01-03", "KØBT", "Test A/S", "DK0000000001", "10", "100", "-1000", "10", "9000"),
    ]) + "\r\n", encoding="utf-16")
    man = _manual(tmp_path, ["2024-03-01,111,SOLGT,Test A/S,DK0000000001,10,150,DKK,1500,,screenshot",
                             "2024-03-01,111,KØBT,Ny Fond,IE0000000009,5,100,EUR,-3000,NYF.DE,screenshot"])
    df = load_exports([exp], [man])
    led = build_ledger(df)
    assert led.realisations[0].gevinst_dkk == pytest.approx(500)
    assert led.cash["111"] == pytest.approx(9000 + 1500 - 3000)
    assert [p.isin for p in led.open_positions()] == ["IE0000000009"]
    assert df.loc[df["manuel"], "symbol"].tolist() == ["", "NYF.DE"]


def test_manual_transaction_dropped_when_export_has_it(tmp_path):
    exp = tmp_path / "e.csv"
    exp.write_text(HEADER + "\r\n" + "\r\n".join([
        row(1, "2024-01-02", "INDBETALING", beloeb="10000", saldo="10000"),
        row(2, "2024-01-04", "KØBT", "Test A/S", "DK0000000001", "10", "100", "-1000", "10", "9000"),
    ]) + "\r\n", encoding="utf-16")
    man = _manual(tmp_path, ["2024-01-03,111,KØBT,Test A/S,DK0000000001,10,100,DKK,-1000,,screenshot"])
    df = load_exports([exp], [man])
    assert not df["manuel"].any()
    assert build_ledger(df).open_positions()[0].antal == 10
