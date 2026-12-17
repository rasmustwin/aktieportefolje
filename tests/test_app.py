import tomllib

import pytest

from portefolje.app import App, dump_toml, _vtuple


def test_dump_toml_roundtrip():
    raw = {"person": {"gift": True, "aegtefaelle_aktieindkomst": 0},
           "depoter": {"123": {"navn": "Frit depot", "type": "frit"}, "456": {"navn": "ASK", "type": "ask"}},
           "kostpris": {"DK0060534915": 12345.0},
           "skat": {"progressionsgraense": {"2027": 95000}},
           "benchmark": {"symbol": "IWDA.AS", "liste": [{"symbol": "X", "navn": "Y"}]},
           "overvaagning": {"symboler": ["NOVO-B.CO"]}}
    assert tomllib.loads(dump_toml(raw)) == raw


def test_settings_and_upload(tmp_path):
    app = App(tmp_path)
    app.save_settings({"gift": True, "depoter": [{"id": "123", "type": "ask", "navn": ""}, {"id": "../x", "type": "frit"}],
                       "kostpris": [{"isin": "DK0060534915", "kostpris": 1000.5}]})
    raw = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert raw["person"]["gift"] is True
    assert raw["depoter"]["123"] == {"navn": "Aktiesparekonto", "type": "ask"}
    assert "x" in raw["depoter"] and "../x" not in raw["depoter"]
    assert raw["kostpris"]["DK0060534915"] == 1000.5
    with pytest.raises(ValueError):
        app.save_upload("evil.exe", b"Id;Bogf\xf8ringsdag")
    with pytest.raises(ValueError):
        app.save_upload("tilfaeldig.csv", b"hello world")
    name = app.save_upload("../../eksport.csv", "Id\tBogføringsdag\tDepot\tISIN\n".encode("utf-16"))
    assert (tmp_path / "data" / "nordnet" / name).exists() and "/" not in name


def test_version_compare():
    assert _vtuple("0.10.0") > _vtuple("0.9.3")
    assert _vtuple("v1.0") > _vtuple("0.9")


def test_save_manual(tmp_path, monkeypatch):
    app = App(tmp_path)
    monkeypatch.setattr(app, "build_async", lambda offline=False: True)
    csv = "dato,depot,type,navn,isin,antal,kurs,valuta,beloeb_dkk,symbol,kilde\n2026-12-17,1,SOLGT,Tesla,US88160R1014,14,374.41,USD,36482.11,,screenshot\n"
    name = app.save_manual(csv.encode())
    assert (tmp_path / "data" / "manuelle" / name).read_text(encoding="utf-8") == csv
    with pytest.raises(ValueError):
        app.save_manual(b"noget andet")
    with pytest.raises(ValueError):
        app.save_manual(csv.replace("SOLGT", "BYTTET").encode())
    assert len(list((tmp_path / "data" / "manuelle").glob("*.csv"))) == 1
