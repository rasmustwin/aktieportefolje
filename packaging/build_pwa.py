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
# Tekstgenkendelse til "Tilføj fra screenshot" (Tesseract, Apache-2.0). Hostes sammen med appen,
# så billederne aldrig forlader telefonen, og der ikke hentes kode fra andre servere.
OCR = [
    ("https://registry.npmjs.org/tesseract.js/-/tesseract.js-7.0.0.tgz",
     "sha512-exPBkd+z+wM1BuMkx/Bjv43OeLBxhL5kKWsz/9JY+DXcXdiBjiAch0V49QR3oAJqCaL5qURE0vx9Eo+G5YE7mA==",
     {"package/dist/tesseract.min.js": "tesseract.min.js", "package/dist/worker.min.js": "worker.min.js", "package/LICENSE.md": "LICENSE-tesseract.js.md"}),
    ("https://registry.npmjs.org/tesseract.js-core/-/tesseract.js-core-7.0.0.tgz",
     "sha512-WnNH518NzmbSq9zgTPeoF8c+xmilS8rFIl1YKbk/ptuuc7p6cLNELNuPAzcmsYw450ca6bLa8j3t0VAtq435Vw==",
     {f"package/{n}": f"core/{n}" for n in ("tesseract-core-lstm.wasm.js", "tesseract-core-simd-lstm.wasm.js", "tesseract-core-relaxedsimd-lstm.wasm.js", "LICENSE")}),
    ("https://registry.npmjs.org/@tesseract.js-data/dan/-/dan-1.0.0.tgz",
     "sha512-nlR/VS/YKJs8u0SSa3C+wUTIopPIKwVG016T4/Lk2BsUOME3EkXgHWyGbzfobd5+6dwA+FYaUB17GVgIo7Zphg==",
     {"package/4.0.0_best_int/dan.traineddata.gz": "lang/dan.traineddata.gz"}),
]


def fetch_ocr() -> None:
    import base64
    import hashlib
    import io
    import tarfile
    import urllib.request

    cache = ROOT / "packaging" / ".ocr-cache"
    cache.mkdir(exist_ok=True)
    for url, integrity, files in OCR:
        tgz = cache / url.rsplit("/", 1)[1]
        if not tgz.exists():
            tgz.write_bytes(urllib.request.urlopen(url, timeout=120).read())
        data = tgz.read_bytes()
        if "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode() != integrity:
            tgz.unlink()
            raise SystemExit(f"Forkert checksum for {url}")
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            names = set(tf.getnames())
            for src, dst in files.items():
                if src not in names:
                    if src.endswith("LICENSE.md") or src.endswith("LICENSE"):
                        continue
                    raise SystemExit(f"{src} mangler i {url}")
                out = OUT / "ocr" / dst
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(tf.extractfile(src).read())


fetch_ocr()
(OUT / ".nojekyll").write_text("")
print("PWA bygget i", OUT)
