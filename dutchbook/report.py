"""Write the static site: one HTML file with the scan inlined."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path


def write_site(out: Path, pub: dict) -> Path:
    tpl = resources.files("dutchbook").joinpath("templates/index.html").read_text(encoding="utf-8")
    data = json.dumps(pub, separators=(",", ":")).replace("</", "<\\/")
    html = tpl.replace("__DATA__", data)
    p = Path(out) / "index.html"
    p.write_text(html, encoding="utf-8")
    return p
