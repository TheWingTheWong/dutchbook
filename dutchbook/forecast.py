"""The market's own forecast with its contradictions taken out.

For a group, ``incoherence`` finds the probability vector q over worlds that
reproduces every YES mid price as closely as possible (Chebyshev distance).
q is what the market believes once it is forced to believe one thing.
"""

from __future__ import annotations

from .model import leg_payoff


def forecasts(results, top: int = 24):
    pool = [
        r for r in results
        if not r["conditional"] and r.get("_qmid") is not None and r["n_contracts"] >= 3
        and r["volume24h"] > 0
    ]
    pool.sort(key=lambda r: -r["volume24h"])
    out = []
    seen_titles = set()
    for r in pool:
        if r["title"] in seen_titles:
            continue
        seen_titles.add(r["title"])
        g = r["_g"]
        q = r["_qmid"]
        legs = []
        for c in g.contracts:
            fair = sum(qw * a for qw, a in zip(q, leg_payoff(c.payoff, "YES")))
            legs.append({
                "label": c.label,
                "bid": float(c.yes_bid) if c.yes_bid is not None else None,
                "ask": float(c.yes_ask) if c.yes_ask is not None else None,
                "mid": float(c.mid) if c.mid is not None else None,
                "coherent": fair,
                "lo": c.lo, "hi": c.hi,
            })
        out.append({
            "key": r["key"], "venue": r["venue"], "title": r["title"], "kind": r["kind"], "url": r["url"],
            "volume24h": r["volume24h"], "incoherence": r["incoherence"],
            "worlds": g.worlds, "q": q, "legs": legs,
        })
        if len(out) >= top:
            break
    return out
