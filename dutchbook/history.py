"""Append one summary line per scan, so the site can show how this moves."""

from __future__ import annotations

import gzip
import json
import statistics
import sys
from pathlib import Path


def summary(pub: dict) -> dict:
    gs = [g for g in pub["groups"] if not g["conditional"]]
    books = [g for g in gs if g.get("sized", {}).get("ok")]
    inc = [g["incoherence"] for g in gs if g.get("incoherence") is not None]
    return {
        "t": pub["meta"]["taken_at"],
        "events": sum(pub["meta"]["events"].values()),
        "groups": len(gs),
        "certified": sum(1 for g in gs if g.get("certificate", {}).get("ok")),
        "prefee": sum(1 for g in gs if g["prefee"] == "arb"),
        "books": len(books),
        "profit": round(sum(g["sized"]["profit_f"] for g in books), 2),
        "capital": round(sum(g["sized"]["cost_f"] for g in books), 2),
        "median_incoherence": statistics.median(inc) if inc else None,
    }


def main():
    res, hist = Path(sys.argv[1]), Path(sys.argv[2])
    raw = gzip.decompress(res.read_bytes()) if res.suffix == ".gz" else res.read_bytes()
    row = summary(json.loads(raw))
    with hist.open("a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps(row))


if __name__ == "__main__":
    main()
