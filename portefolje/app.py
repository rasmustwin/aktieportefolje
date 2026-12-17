"""Lokalt program: dashboard i browseren med upload af Nordnet-filer og automatisk opdatering.

Kører kun på denne computer (127.0.0.1). Intet sendes ud, bortset fra opslag af kurser,
valuta og nyheder hos Yahoo Finance og et tjek for nye versioner på GitHub.
Programmet kan ikke handle, flytte penge eller ændre noget hos Nordnet.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import _version

PORT = 8765
APP_NAME = "Aktieportefolje"
EXE_NAME = "Aktieportefolje.exe"
MAX_UPLOAD = 25 * 1024 * 1024
IDLE_EXIT = 15 * 60          # luk selv, når ingen side har været åben i 15 min.
REBUILD_AFTER = 2 * 3600     # hent nye kurser, hvis dashboardet er over 2 timer gammelt
FROZEN = getattr(sys, "frozen", False)
WIN = sys.platform.startswith("win")
HERE = Path(__file__).parent
log = logging.getLogger("app")


# ---------------------------------------------------------------- mapper
def home_dir() -> Path:
    if os.environ.get("AKTIEPORTEFOLJE_HJEM"):
        return Path(os.environ["AKTIEPORTEFOLJE_HJEM"])
    docs = Path.home() / "Documents"
    return (docs if docs.exists() else Path.home()) / APP_NAME


def install_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


# ---------------------------------------------------------------- config.toml
def _toml_val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_val(x)}" for k, x in v.items()) + " }"
    raise TypeError(type(v))


def _toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", k) else json.dumps(str(k), ensure_ascii=False)


def dump_toml(d: dict) -> str:
    """Lille TOML-skriver til de enkle strukturer i config.toml."""
    lines = ["# Skrevet af Aktieportefølje-programmet. Du kan rette den, men programmet kan overskrive den.", ""]
    flat = lambda v: isinstance(v, dict) and all(not isinstance(x, dict) for x in v.values())

    def table(name: str, t: dict):
        lines.append(f"[{name}]")
        subs = []
        for k, v in t.items():
            if isinstance(v, dict) and not flat(v):
                subs.append((k, v))
            else:
                lines.append(f"{_toml_key(k)} = {_toml_val(v)}")
        lines.append("")
        for k, v in subs:
            table(f"{name}.{_toml_key(k)}", v)

    for k, v in d.items():
        if not isinstance(v, dict):
            lines.insert(2, f"{_toml_key(k)} = {_toml_val(v)}")
    for k, v in d.items():
        if isinstance(v, dict):
            table(_toml_key(k), v)
    return "\n".join(lines).rstrip() + "\n"


def read_cfg(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception as e:  # noqa: BLE001
        log.warning("config.toml kunne ikke læses: %s", e)
        return {}


# ---------------------------------------------------------------- tilstand
class App:
    def __init__(self, root: Path):
        self.root = root
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.status = {"bygger": False, "trin": "", "fejl": None, "bygget": None, "version": _version.VERSION, "opdatering": None}
        self.last_seen = time.time()
        self.update_info: dict | None = None
        (root / "data" / "nordnet").mkdir(parents=True, exist_ok=True)
        (root / "output").mkdir(parents=True, exist_ok=True)
        out = self.dash_path
        if out.exists():
            self.status["bygget"] = datetime.fromtimestamp(out.stat().st_mtime).isoformat(timespec="seconds")

    # stier
    @property
    def cfg_path(self) -> Path:
        return self.root / "config.toml"

    @property
    def csv_dir(self) -> Path:
        return self.root / "data" / "nordnet"

    @property
    def dash_path(self) -> Path:
        return self.root / "output" / "dashboard.html"

    def csv_files(self) -> list[Path]:
        return sorted(self.csv_dir.glob("*.csv"))

    def needs_setup(self) -> bool:
        if not self.csv_files():
            return True
        raw = read_cfg(self.cfg_path)
        return not raw.get("depoter")

    def stale(self) -> bool:
        out = self.dash_path
        if not out.exists():
            return True
        t = out.stat().st_mtime
        files = self.csv_files() + sorted((self.root / "data" / "manuelle").glob("*.csv"))
        newest = max([p.stat().st_mtime for p in files] + [self.cfg_path.stat().st_mtime if self.cfg_path.exists() else 0])
        return newest > t or time.time() - t > REBUILD_AFTER

    # depoter fundet i filerne
    def found_depots(self) -> list[dict]:
        from .nordnet_csv import load_exports
        files = self.csv_files()
        if not files:
            return []
        try:
            df = load_exports(files)
        except Exception as e:  # noqa: BLE001
            log.exception("kunne ikke læse filer")
            return [{"fejl": str(e)}]
        raw = read_cfg(self.cfg_path).get("depoter", {})
        out = []
        for dep, g in df.groupby("depot"):
            types = " ".join(sorted(set(str(x).upper() for x in g["type"].dropna())))
            cur = raw.get(str(dep), {})
            guess = "ask" if "ASK" in types or "AKTIESPARE" in types else "frit"
            out.append({"id": str(dep), "navn": cur.get("navn", ""), "type": cur.get("type", guess), "antal": int(len(g)),
                        "fra": str(g["handelsdag"].min())[:10] if "handelsdag" in g else ""})
        return out

    def missing_cost(self) -> list[dict]:
        p = self.root / "output" / "data.json"
        if not p.exists():
            return []
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return []
        raw = read_cfg(self.cfg_path).get("kostpris", {})
        seen, out = set(), []
        for q in d.get("positioner", []) + d.get("realiseret", []):
            isin = q.get("isin") or q.get("key")
            if q.get("ukendt_kostpris") and isin and isin not in seen:
                seen.add(isin)
                out.append({"isin": isin, "navn": q.get("navn"), "antal": q.get("antal"), "kostpris": raw.get(isin)})
        names = {(q.get("isin") or q.get("key")): q.get("navn") for q in d.get("positioner", []) + d.get("realiseret", [])}
        for isin, v in raw.items():
            if isin not in seen:
                out.append({"isin": isin, "navn": names.get(isin, isin), "antal": None, "kostpris": v})
        return out

    def save_settings(self, s: dict):
        raw = read_cfg(self.cfg_path)
        person = raw.setdefault("person", {})
        person["gift"] = bool(s.get("gift", False))
        if "aegtefaelle_aktieindkomst" in s:
            person["aegtefaelle_aktieindkomst"] = float(s.get("aegtefaelle_aktieindkomst") or 0)
        dep = {}
        for d in s.get("depoter", []):
            did = re.sub(r"[^0-9A-Za-z_-]", "", str(d.get("id", "")))[:40]
            if not did:
                continue
            typ = "ask" if d.get("type") == "ask" else "frit"
            navn = str(d.get("navn") or ("Aktiesparekonto" if typ == "ask" else "Frit depot"))[:60]
            dep[did] = {"navn": navn, "type": typ}
        if dep:
            raw["depoter"] = dep
        kp = raw.get("kostpris", {})
        for k in s.get("kostpris", []):
            isin = re.sub(r"[^0-9A-Za-z:_. -]", "", str(k.get("isin", "")))[:60]
            try:
                v = float(str(k.get("kostpris", "")).replace(".", "").replace(",", ".")) if isinstance(k.get("kostpris"), str) else float(k.get("kostpris"))
            except (TypeError, ValueError):
                v = None
            if isin and v and v > 0:
                kp[isin] = v
            elif isin and isin in kp and not v:
                kp.pop(isin)
        if kp:
            raw["kostpris"] = kp
        self.cfg_path.write_text(dump_toml(raw), encoding="utf-8")

    def save_upload(self, name: str, body: bytes) -> str:
        base = Path(name).name
        base = re.sub(r"[^0-9A-Za-zÆØÅæøå_. ()-]", "_", base)[:120] or "eksport.csv"
        if not base.lower().endswith(".csv"):
            raise ValueError("Kun CSV-filer fra Nordnet")
        head = body[:4000]
        txt = None
        for enc in ("utf-16", "utf-8-sig", "cp1252"):
            try:
                txt = head.decode(enc, errors="strict") if enc != "utf-16" or head[:2] in (b"\xff\xfe", b"\xfe\xff") else None
                if txt:
                    break
            except UnicodeDecodeError:
                continue
        if not txt or not re.search(r"(?i)(bogf|handelsdag|transaktion|depot|isin)", txt):
            raise ValueError("Filen ligner ikke en transaktionseksport fra Nordnet")
        dest = self.csv_dir / base
        if dest.exists() and dest.read_bytes() != body:
            dest = self.csv_dir / f"{dest.stem}-{datetime.now():%Y%m%d%H%M%S}.csv"
        dest.write_bytes(body)
        return dest.name

    def save_manual(self, body: bytes) -> str:
        """Gem manuelle transaktioner (fx aflæst fra et screenshot) i data/manuelle."""
        from .nordnet_csv import MANUAL_COLUMNS, read_manual
        text = body.decode("utf-8")
        if not text.startswith(",".join(MANUAL_COLUMNS[:9])):
            raise ValueError("Ukendt format for manuelle transaktioner")
        d = self.root / "data" / "manuelle"
        d.mkdir(parents=True, exist_ok=True)
        stem, n = f"{datetime.now():%Y-%m-%d-%H%M%S}", 1
        dest = d / f"{stem}.csv"
        while dest.exists():
            n += 1
            dest = d / f"{stem}-{n}.csv"
        dest.write_text(text, encoding="utf-8")
        try:
            read_manual(dest)
        except Exception:
            dest.unlink()
            raise
        self.build_async()
        return dest.name

    # bygning
    def build_async(self, offline: bool = False) -> bool:
        if self.status["bygger"]:
            return False
        threading.Thread(target=self._build, args=(offline,), daemon=True).start()
        return True

    def _build(self, offline: bool):
        with self.lock:
            self.status.update(bygger=True, fejl=None, trin="Læser dine Nordnet-filer")
            try:
                from .config import load_config
                from .dashboard import _clean, render
                from .engine import Portfolio
                cfg = load_config(self.cfg_path)
                cfg.data_dir = self.root / "data"
                self.status["trin"] = "Henter kurser, valuta og nyheder"
                pf = Portfolio(cfg, offline=offline)
                data = pf.build()
                data["app"] = {"version": _version.VERSION}
                self.status["trin"] = "Bygger dashboardet"
                (self.root / "output" / "data.json").write_text(json.dumps(_clean(data), ensure_ascii=False, default=str), encoding="utf-8")
                render(data, self.dash_path)
                self.status["bygget"] = datetime.now().isoformat(timespec="seconds")
                log.info("dashboard bygget")
            except SystemExit as e:
                self.status["fejl"] = str(e)
            except Exception as e:  # noqa: BLE001
                log.exception("bygning fejlede")
                self.status["fejl"] = f"{type(e).__name__}: {e}"
            finally:
                self.status.update(bygger=False, trin="")

    # versioner
    def check_update(self):
        repo = _version.REPO
        if not repo:
            return
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                         headers={"Accept": "application/vnd.github+json", "User-Agent": APP_NAME})
            with urllib.request.urlopen(req, timeout=10) as r:
                rel = json.loads(r.read().decode())
            tag = str(rel.get("tag_name", "")).lstrip("v")
            asset = next((a for a in rel.get("assets", []) if a.get("name") == EXE_NAME), None)
            if tag and _vtuple(tag) > _vtuple(_version.VERSION) and asset:
                self.update_info = {"version": tag, "url": asset["browser_download_url"], "noter": (rel.get("body") or "")[:2000]}
                self.status["opdatering"] = {"version": tag, "noter": self.update_info["noter"]}
        except Exception as e:  # noqa: BLE001
            log.info("kunne ikke tjekke for opdatering: %s", e)

    def apply_update(self) -> str:
        if not (FROZEN and WIN and self.update_info):
            return "Opdatering virker kun i Windows-programmet"
        exe = Path(sys.executable)
        new = exe.with_name("Aktieportefolje.ny.exe")
        url = self.update_info["url"]
        if not url.startswith("https://github.com/"):
            return "Ukendt adresse"
        req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=120) as r, open(new, "wb") as f:
            shutil.copyfileobj(r, f)
        if new.stat().st_size < 5_000_000:
            new.unlink(missing_ok=True)
            return "Den hentede fil ser forkert ud"
        bat = exe.with_name("opdater.bat")
        bat.write_text(
            "@echo off\r\n:vent\r\ntimeout /t 1 /nobreak >nul\r\n"
            f'move /y "{new}" "{exe}" >nul 2>&1 || goto vent\r\n'
            f'start "" "{exe}" --efter-opdatering\r\ndel "%~f0"\r\n', encoding="cp1252")
        subprocess.Popen(["cmd", "/c", str(bat)], creationflags=0x08000000 | 0x00000008, close_fds=True)
        threading.Timer(1.0, lambda: os._exit(0)).start()
        return ""


def pwa_url() -> str:
    if not _version.REPO or "/" not in _version.REPO:
        return ""
    owner, repo = _version.REPO.split("/", 1)
    return f"https://{owner.lower()}.github.io/{repo}/"


def _vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


# ---------------------------------------------------------------- http
def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = APP_NAME

        def log_message(self, fmt, *args):  # stille
            log.debug(fmt, *args)

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def _send(self, code: int, body: bytes | str, ctype="text/html; charset=utf-8", extra: dict | None = None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, "Forbudt")
            app.last_seen = time.time()
            u = urlparse(self.path)
            if u.path == "/":
                if app.needs_setup() or not app.dash_path.exists():
                    return self._redirect("/opsaetning")
                if app.stale():
                    app.build_async()
                html = app.dash_path.read_text(encoding="utf-8")
                inject = f"<script>window.APP={{token:{json.dumps(app.token)},version:{json.dumps(_version.VERSION)}}};</script>"
                html = html.replace("<head>", "<head>" + inject, 1)
                return self._send(200, html)
            if u.path == "/opsaetning":
                return self._send(200, SETUP_HTML.replace("__TOKEN__", app.token).replace("__VERSION__", _version.VERSION))
            if u.path == "/api/status":
                return self._json(app.status)
            if u.path == "/api/ping":
                return self._json({"app": APP_NAME, "version": _version.VERSION})
            if u.path == "/api/tilstand":
                raw = read_cfg(app.cfg_path)
                return self._json({"filer": [p.name for p in app.csv_files()], "depoter": app.found_depots(),
                                   "gift": bool(raw.get("person", {}).get("gift", False)), "kostpris": app.missing_cost(),
                                   "mappe": str(app.root), "status": app.status})
            return self._send(404, "Ikke fundet")

        def _redirect(self, to: str):
            self.send_response(302)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):  # noqa: N802
            if not self._host_ok() or not secrets.compare_digest(self.headers.get("X-Token", ""), app.token):
                return self._send(403, "Forbudt")
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                return self._send(403, "Forbudt")
            app.last_seen = time.time()
            u = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                return self._json({"fejl": "Filen er for stor"}, 413)
            body = self.rfile.read(n) if n else b""
            try:
                if u.path == "/api/upload":
                    name = parse_qs(u.query).get("navn", ["eksport.csv"])[0]
                    return self._json({"gemt": app.save_upload(name, body)})
                if u.path == "/api/manuel":
                    return self._json({"gemt": app.save_manual(body)})
                if u.path == "/api/slet":
                    name = Path(json.loads(body or b"{}").get("navn", "")).name
                    p = app.csv_dir / name
                    if name.lower().endswith(".csv") and p.exists():
                        p.unlink()
                    return self._json({"ok": True})
                if u.path == "/api/indstillinger":
                    app.save_settings(json.loads(body or b"{}"))
                    return self._json({"ok": True})
                if u.path == "/api/byg":
                    app.build_async(offline=bool(json.loads(body or b"{}").get("offline")))
                    return self._json({"ok": True})
                if u.path == "/api/opdater-program":
                    err = app.apply_update()
                    return self._json({"ok": not err, "fejl": err or None})
                if u.path == "/api/mobil":
                    src = app.root / "output" / "data.json"
                    if not src.exists():
                        return self._json({"fejl": "Byg dashboardet først"}, 400)
                    dst = app.root / "Aktieportefolje-mobil.json"
                    shutil.copyfile(src, dst)
                    if WIN:
                        subprocess.Popen(["explorer", "/select,", str(dst)])
                    return self._json({"ok": True, "fil": str(dst), "url": pwa_url()})
                if u.path == "/api/aabn-mappe":
                    if WIN:
                        os.startfile(app.root)  # type: ignore[attr-defined]
                    return self._json({"ok": True})
            except ValueError as e:
                return self._json({"fejl": str(e)}, 400)
            return self._send(404, "Ikke fundet")

    return H


# ---------------------------------------------------------------- Windows: installation og genveje
def ensure_installed() -> bool:
    """Første gang: kopiér programmet til %LOCALAPPDATA% og lav genveje. True = genstartet derfra."""
    if not (FROZEN and WIN) or os.environ.get("AKTIEPORTEFOLJE_INSTALLER") == "0":
        return False
    exe = Path(sys.executable)
    target = install_dir() / EXE_NAME
    try:
        if exe.resolve() == target.resolve():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(exe, target)
        ps = (
            "$w=New-Object -ComObject WScript.Shell;"
            "foreach($d in @([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'))){"
            f"$s=$w.CreateShortcut((Join-Path $d 'Aktieportefølje.lnk'));$s.TargetPath='{target}';"
            f"$s.WorkingDirectory='{target.parent}';$s.Description='Aktieportefølje';$s.IconLocation='{target},0';$s.Save()}}"
        )
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       creationflags=0x08000000, timeout=30, check=False)
        subprocess.Popen([str(target), "--foerste-gang"], close_fds=True)
        return True
    except Exception:  # noqa: BLE001
        log.exception("installation fejlede, kører herfra")
        return False


def already_running() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == APP_NAME
    except Exception:  # noqa: BLE001
        return False


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = home_dir()
    root.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(root / "program.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    if ensure_installed():
        return 0
    url = f"http://127.0.0.1:{PORT}/"
    if already_running():
        webbrowser.open(url)
        return 0
    app = App(root)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(app))
    except OSError:
        log.exception("port optaget")
        return 1
    threading.Thread(target=app.check_update, daemon=True).start()
    if not app.needs_setup() and app.stale():
        app.build_async()
    if "--ingen-browser" not in argv and "--efter-opdatering" not in argv:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    def watchdog():
        while True:
            time.sleep(30)
            if not app.status["bygger"] and time.time() - app.last_seen > IDLE_EXIT:
                log.info("ingen åbne sider, lukker")
                os._exit(0)
    threading.Thread(target=watchdog, daemon=True).start()
    log.info("kører på %s, data i %s", url, root)
    srv.serve_forever()
    return 0


SETUP_HTML = (HERE / "templates" / "opsaetning.html").read_text(encoding="utf-8") if (HERE / "templates" / "opsaetning.html").exists() else "<h1>Opsætning mangler</h1>"
