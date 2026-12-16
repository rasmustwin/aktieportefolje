"""Bygger et selvstændigt HTML-dashboard (ingen server, åbner direkte i browseren)."""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).parent


def _clean(o):
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item"):  # numpy-tal
        return _clean(o.item())
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return o


def render(data: dict, out: Path) -> Path:
    tpl = (HERE / "templates" / "dashboard.html").read_text(encoding="utf-8")
    payload = json.dumps(_clean(data), ensure_ascii=False, default=str).replace("</", "<\\/")
    echarts = (HERE / "static" / "echarts.min.js").read_text(encoding="utf-8")
    # Simpel erstatning i stedet for en skabelonmotor (JS-koden bruger selv ${...})
    html = tpl.replace("{{ data|safe }}", payload).replace("{{ echarts|safe }}", echarts)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out
