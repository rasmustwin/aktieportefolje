"""Indlæsning af Nordnets transaktionseksport (transactions-and-notes-export.csv).

Nordnet eksporterer som UTF-16 med tabulator som skilletegn og komma som
decimaltegn. Kolonnen "Valuta" går igen flere gange, så vi omdøber dem efter
den kolonne, de hører til.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

# Kolonnenavne efter omdøbning af de gentagne "Valuta"-kolonner
COLUMNS = [
    "id", "bogfoeringsdag", "handelsdag", "valoerdag", "depot", "type",
    "navn", "isin", "antal", "kurs", "rente", "afgifter", "afgifter_valuta",
    "beloeb", "beloeb_valuta", "indkoebsvaerdi", "indkoebsvaerdi_valuta",
    "resultat", "resultat_valuta", "totalt_antal", "saldo", "vekslingskurs",
    "tekst", "makuleringsdato", "notanummer", "verifikationsnummer",
    "kurtage", "kurtage_valuta", "middelkurs", "oprindelig_rente",
]

NUMERIC = [
    "antal", "kurs", "rente", "afgifter", "beloeb", "indkoebsvaerdi",
    "resultat", "totalt_antal", "saldo", "vekslingskurs", "kurtage",
    "middelkurs", "oprindelig_rente",
]


def _read_raw(path: Path) -> pd.DataFrame:
    raw = path.read_bytes()
    for enc in ("utf-16", "utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover
        raise ValueError(f"Kan ikke læse tegnsættet i {path}")
    from io import StringIO

    sep = "\t" if text.count("\t") > text.count(";") else ";"
    return pd.read_csv(StringIO(text), sep=sep, dtype=str, keep_default_na=False)


def _to_float(series: pd.Series) -> pd.Series:
    s = (
        series.astype(str)
        .str.replace(" ", "", regex=False)
        .str.replace(" ", "", regex=False)
        .str.replace(".", "", regex=False)  # tusindtalsseparator, hvis den findes
        .str.replace(",", ".", regex=False)
        .replace({"": None, "nan": None})
    )
    return pd.to_numeric(s, errors="coerce")


def read_export(path: str | Path) -> pd.DataFrame:
    """Læs én Nordnet-eksport og returnér en normaliseret DataFrame."""
    path = Path(path)
    df = _read_raw(path)
    if len(df.columns) != len(COLUMNS):
        raise ValueError(
            f"{path.name}: forventede {len(COLUMNS)} kolonner, fandt {len(df.columns)}. "
            "Har Nordnet ændret eksportformatet?"
        )
    df.columns = COLUMNS
    for col in NUMERIC:
        df[col] = _to_float(df[col])
    for col in ("bogfoeringsdag", "handelsdag", "valoerdag", "makuleringsdato"):
        df[col] = pd.to_datetime(df[col].replace("", None), errors="coerce").dt.date
    df["type"] = df["type"].str.replace(r"\s+", " ", regex=True).str.strip()
    df["navn"] = df["navn"].str.strip()
    df["isin"] = df["isin"].str.strip()
    df["depot"] = df["depot"].astype(str).str.strip()
    df["kilde"] = path.name
    return df


def load_exports(paths: list[Path]) -> pd.DataFrame:
    """Læs flere eksporter, fjern dubletter (samme Id) og annullerede posteringer."""
    frames = [read_export(p) for p in paths]
    if not frames:
        return pd.DataFrame(columns=COLUMNS + ["kilde"])
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates(subset="id", keep="last")
    # Makulerede (annullerede) posteringer tæller ikke med
    df = df[df["makuleringsdato"].isna()]
    # Kronologisk: handelsdag, derefter Nordnets id (stigende = senere)
    df["_sort_date"] = df["handelsdag"].fillna(df["bogfoeringsdag"])
    df["_id_num"] = pd.to_numeric(df["id"], errors="coerce")
    # Samme dag: selskabshændelser (ombytning, split) før handler, så et salg
    # efter en ombytning rammer det nye papir.
    is_trade = df["type"].isin(["KØBT", "SOLGT"])
    df["_prio"] = is_trade.astype(int)
    df = df.sort_values(["_sort_date", "_prio", "bogfoeringsdag", "_id_num"]).reset_index(drop=True)
    return df.drop(columns=["_id_num", "_prio"])
