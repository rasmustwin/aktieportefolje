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


# Manuelle transaktioner (fx aflæst fra et screenshot i appen), indtil de kommer
# med i en rigtig Nordnet-eksport. Simpel UTF-8 CSV med punktum som decimaltegn.
MANUAL_COLUMNS = ["dato", "depot", "type", "navn", "isin", "antal", "kurs", "valuta", "beloeb_dkk", "symbol", "kilde"]
MANUAL_TYPES = {"KØBT", "SOLGT", "UDBYTTE", "UDBYTTESKAT", "INDBETALING", "HÆVNING"}


def read_manual(path: str | Path) -> pd.DataFrame:
    """Læs én fil med manuelle transaktioner og form den som en Nordnet-eksport."""
    path = Path(path)
    m = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in MANUAL_COLUMNS[:9] if c not in m.columns]
    if missing:
        raise ValueError(f"{path.name}: mangler kolonnerne {', '.join(missing)}")
    rows = []
    for i, r in m.iterrows():
        t = r["type"].strip().upper()
        if t not in MANUAL_TYPES:
            raise ValueError(f"{path.name} linje {i + 2}: ukendt type {r['type']!r}")
        d = pd.to_datetime(r["dato"]).date()
        num = lambda v: float(v) if str(v).strip() not in ("", "nan") else None
        row = {c: None for c in COLUMNS}
        row.update(id=f"M-{path.stem}-{i}", bogfoeringsdag=d, handelsdag=d, valoerdag=d, depot=str(r["depot"]).strip(),
                   type=t, navn=r["navn"].strip(), isin=r["isin"].strip(), antal=num(r["antal"]), kurs=num(r["kurs"]),
                   beloeb=num(r["beloeb_dkk"]), beloeb_valuta="DKK", indkoebsvaerdi_valuta=r["valuta"].strip() or None,
                   resultat_valuta=r["valuta"].strip() or None, tekst=f"Manuel ({r.get('kilde', '') or 'app'})")
        row["kilde"] = path.name
        row["manuel"] = True
        row["symbol"] = (r.get("symbol") or "").strip()
        rows.append(row)
    return pd.DataFrame(rows)


def _drop_known_manual(df: pd.DataFrame) -> pd.DataFrame:
    """En manuel postering udgår, når samme handel findes i en rigtig eksport."""
    man = df["manuel"].fillna(False).astype(bool)
    if not man.any():
        return df
    real = df[~man]
    keep = []
    for idx, r in df[man].iterrows():
        cand = real[(real["depot"] == r["depot"]) & (real["type"] == r["type"])]
        if r["isin"]:
            cand = cand[cand["isin"] == r["isin"]]
        else:
            cand = cand[cand["navn"].str.lower().str[:12] == r["navn"].lower()[:12]]
        if r["antal"] is not None and not pd.isna(r["antal"]):
            cand = cand[(cand["antal"] - r["antal"]).abs() < 1e-6]
        d = r["handelsdag"]
        near = cand["handelsdag"].map(lambda x: x is not None and not pd.isna(x) and abs((x - d).days) <= 4)
        if not near.any():
            keep.append(idx)
    return pd.concat([df[~man], df.loc[keep]]).sort_index()


def _fill_manual_saldo(df: pd.DataFrame) -> pd.DataFrame:
    """Manuelle posteringer får kontantsaldo ud fra seneste rigtige saldo i samme depot."""
    man = df["manuel"].fillna(False).astype(bool)
    if not man.any():
        return df
    for depot in df.loc[man, "depot"].unique():
        mrows = df[man & (df["depot"] == depot)].sort_values("bogfoeringsdag", kind="stable")
        real = df[~man & (df["depot"] == depot) & df["saldo"].notna() & df["beloeb"].fillna(0).ne(0)]
        real = real[real["bogfoeringsdag"] <= mrows["bogfoeringsdag"].iloc[0]]
        real = real.assign(_i=pd.to_numeric(real["id"], errors="coerce")).sort_values(["bogfoeringsdag", "_i"])
        bal = float(real["saldo"].iloc[-1]) if len(real) else 0.0
        for idx, r in mrows.iterrows():
            if pd.notna(r["beloeb"]):
                bal += float(r["beloeb"])
                df.at[idx, "saldo"] = round(bal, 2)
    return df


def load_exports(paths: list[Path], manual: list[Path] | None = None) -> pd.DataFrame:
    """Læs flere eksporter, fjern dubletter (samme Id) og annullerede posteringer."""
    frames = [read_export(p) for p in paths] + [read_manual(p) for p in (manual or [])]
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame(columns=COLUMNS + ["kilde"])
    df = pd.concat(frames, ignore_index=True)
    if "manuel" not in df.columns:
        df["manuel"] = False
    df["manuel"] = df["manuel"].fillna(False).astype(bool)
    df = df.drop_duplicates(subset="id", keep="last")
    df = _drop_known_manual(df)
    # Makulerede (annullerede) posteringer tæller ikke med
    df = df[df["makuleringsdato"].isna()]
    # Kronologisk: handelsdag, derefter Nordnets id (stigende = senere)
    df["_sort_date"] = df["handelsdag"].fillna(df["bogfoeringsdag"])
    df["_id_num"] = pd.to_numeric(df["id"], errors="coerce")
    # Samme dag: selskabshændelser (ombytning, split) før handler, så et salg
    # efter en ombytning rammer det nye papir.
    is_trade = df["type"].isin(["KØBT", "SOLGT"])
    df["_prio"] = is_trade.astype(int)
    df = df.sort_values(["_sort_date", "_prio", "bogfoeringsdag", "_id_num"], na_position="last").reset_index(drop=True)
    df = _fill_manual_saldo(df)
    return df.drop(columns=["_id_num", "_prio"])
