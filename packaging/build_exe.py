"""Bygger Aktieportefolje.exe med PyInstaller. Køres af GitHub Actions på Windows (virker også lokalt)."""
import os
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sep = os.pathsep
icon = ROOT / "packaging" / "ikon.ico"
args = [
    str(ROOT / "packaging" / "app_entry.py"),
    "--noconfirm", "--onefile", "--name", "Aktieportefolje",
    "--add-data", f"{ROOT / 'portefolje' / 'templates'}{sep}portefolje/templates",
    "--add-data", f"{ROOT / 'portefolje' / 'static'}{sep}portefolje/static",
    "--collect-all", "curl_cffi",
    "--collect-data", "yfinance",
    "--paths", str(ROOT), "--collect-submodules", "portefolje",
    "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"),
]
if sys.platform.startswith("win"):
    args.append("--noconsole")
if icon.exists():
    args += ["--icon", str(icon)]
PyInstaller.__main__.run(args)
