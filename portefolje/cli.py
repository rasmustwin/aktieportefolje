"""Kommandolinje: `portefolje opdater` henter kurser og bygger dashboardet."""
from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

from .config import load_config
from .dashboard import _clean, render
from .engine import Portfolio


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="portefolje", description="Read-only analyse af din Nordnet-portefølje")
    ap.add_argument("kommando", nargs="?", default="opdater", choices=["opdater", "skat", "json", "app"],
                    help="opdater: byg dashboard · skat: vis årets skat i terminalen · json: dump data · app: start programmet i browseren")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--offline", action="store_true", help="brug kun gemte kurser")
    ap.add_argument("--aaben", action="store_true", help="åbn dashboardet bagefter")
    ap.add_argument("--ud", default="output/dashboard.html")
    a = ap.parse_args(argv)
    if a.kommando == "app":
        from .app import main as app_main
        return app_main([])

    cfg = load_config(a.config)
    pf = Portfolio(cfg, offline=a.offline)
    print(f"Læser {len(pf.csv_files)} Nordnet-eksport(er), {len(pf.df)} posteringer ...", file=sys.stderr)
    data = pf.build()

    if a.kommando == "json":
        json.dump(_clean(data), sys.stdout, ensure_ascii=False, indent=1, default=str)
        return 0
    s = data["skat_i_aar"]
    fmt = lambda x: f"{x:,.0f}".replace(",", ".")
    print(f"\nPorteføljens værdi: {fmt(data['total']['vaerdi'])} kr.  ·  urealiseret: {fmt(data['total']['urealiseret'])} kr.")
    print(f"Aktieindkomst {s['aar']}: {fmt(s['aktieindkomst'])} kr. (grænse {fmt(s['graense'])}) → skat ca. {fmt(s['skat'])} kr.")
    h = data["hoest"]
    if h["over_graense"] > 0 and h["plan"]:
        print(f"Tab-høst kan spare ca. {fmt(h['besparelse'])} kr.:")
        for p in h["plan"]:
            print(f"  • sælg {p['antal_saelg']:.2f} stk. {p['navn']} (realiserer {fmt(-p['realiser'])} kr.)")
    elif h["plads_under_graense"] > 0:
        print(f"Du har {fmt(h['plads_under_graense'])} kr. tilbage under grænsen til 27 %.")
    for w in data["advarsler"]:
        print("  ! " + w)
    if a.kommando == "opdater":
        out = render(data, Path(a.ud))
        print(f"\nDashboard: {out.resolve()}")
        if a.aaben:
            webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
