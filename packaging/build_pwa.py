"""Bygger mobil-appen (PWA) til GitHub Pages i mappen site/. Indeholder ingen data."""
import shutil
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from portefolje import _version  # noqa: E402

SRC = ROOT / "packaging" / "pwa"
OUT = ROOT / "site"
shutil.rmtree(OUT, ignore_errors=True)
OUT.mkdir()
tpl = (ROOT / "portefolje" / "templates" / "dashboard.html").read_text(encoding="utf-8")
echarts = (ROOT / "portefolje" / "static" / "echarts.min.js").read_text(encoding="utf-8")
assert "{{ data|safe }}" in tpl
app = tpl.replace("{{ echarts|safe }}", echarts).replace("{{ data|safe }}", "__PWA_DATA__")
(OUT / "app.html").write_text(app, encoding="utf-8")
for f in ("index.html", "manifest.webmanifest"):
    shutil.copy(SRC / f, OUT / f)
(OUT / "sw.js").write_text((SRC / "sw.js").read_text(encoding="utf-8").replace("__VERSION__", _version.VERSION + "-" + str(abs(hash(app)) % 10**8)), encoding="utf-8")
png = ROOT / "packaging" / "ikon.png"
if not png.exists():
    import runpy
    runpy.run_path(str(ROOT / "packaging" / "make_icon.py"))
im = Image.open(png).convert("RGBA")
for s in (180, 192, 512):
    bg = Image.new("RGBA", (s, s), (7, 10, 18, 255))
    bg.alpha_composite(im.resize((s, s), Image.LANCZOS))
    bg.convert("RGB").save(OUT / f"ikon-{s}.png")
(OUT / ".nojekyll").write_text("")
print("PWA bygget i", OUT)
