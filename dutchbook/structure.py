"""Turn related contracts into a world space and a payoff matrix.

A *world* is one complete answer to "how does this all resolve?". Each
contract's YES leg pays 1 in some worlds and 0 in the others. The builders
below are deliberately conservative: when the venue's wording leaves a
boundary case open (does "above $90,000" include exactly $90,000?), every
reading the venue's rules allow becomes its own world, so a Dutch book has to
win under all of them.
"""

from __future__ import annotations

import itertools
import math
import re
from typing import Optional

from .model import Contract

# ---------------------------------------------------------------- numeric ---

_NUM = r"(?:\$\s?)?-?\d[\d,]*(?:\.\d+)?(?:\s?(?:[kKmMbB](?![a-zA-Z])|%|bps|°\s?[FC]?))?"
_UP = r"(?:above|greater than|more than|over|higher than|at least|exceeds?|>=|>|≥)"
_DOWN = r"(?:below|less than|under|lower than|fewer than|at most|<=|<|≤)"
_MAXV = r"(?:reach(?:es)?|hits?|surpass(?:es)?)"
_MINV = r"(?:dips? to|falls? to|drops? to|dips? below|falls? below|drops? below)"

_RX_BETWEEN = re.compile(rf"between\s+({_NUM})\s+and\s+({_NUM})", re.I)
_RX_DASH = re.compile(rf"({_NUM})\s?(?:-|–|to)\s?({_NUM})", re.I)
_RX_MIN = re.compile(rf"{_MINV}\s+({_NUM})", re.I)
_RX_MAX = re.compile(rf"{_MAXV}\s+(?:a\s+)?(?:new\s+)?(?:high\s+of\s+)?({_NUM})", re.I)
_RX_UP = re.compile(rf"{_UP}\s+({_NUM})", re.I)
_RX_DOWN = re.compile(rf"{_DOWN}\s+({_NUM})", re.I)


def parse_num(s: str) -> Optional[float]:
    t = s.replace("$", "").replace(",", "").replace(" ", "").lower()
    mult = 1.0
    for suf, m in (("bps", 1.0), ("%", 1.0), ("k", 1e3), ("m", 1e6), ("b", 1e9)):
        if t.endswith(suf):
            t = t[: -len(suf)]
            mult = m
            break
    t = re.sub(r"°[fc]?$", "", t)
    try:
        v = float(t) * mult
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse_range(question: str):
    """Return (template, family, lo, hi) or None.

    ``family`` separates the variable being measured: "level" (price at a
    time), "max" (reaches X at any point), "min" (dips to X at any point).
    """
    q = question.strip()
    low_mark = re.search(r"\(low\)|↓", q, re.I) is not None
    high_mark = re.search(r"\(high\)|↑", q, re.I) is not None
    for rx, fam, kind in (
        (_RX_BETWEEN, "level", "between"),
        (_RX_MIN, "min", "down"),
        (_RX_MAX, "max", "up"),
        (_RX_UP, "level", "up"),
        (_RX_DOWN, "level", "down"),
        (_RX_DASH, "level", "between"),
    ):
        m = rx.search(q)
        if not m:
            continue
        tmpl = q[: m.start()] + "{R}" + q[m.end():]
        if fam == "max":
            # "hit X" is a ceiling only if the venue says so; "(Low)" flips it
            verb = m.group(0).split()[0].lower()
            if low_mark and not high_mark:
                fam, kind = "min", "down"
            elif verb.startswith("hit") and not high_mark:
                return None
        if kind == "between":
            a, b = parse_num(m.group(1)), parse_num(m.group(2))
            if a is None or b is None or not a < b:
                return None
            return tmpl, fam, a, b
        v = parse_num(m.group(1))
        if v is None:
            return None
        return (tmpl, fam, v, None) if kind == "up" else (tmpl, fam, None, v)
    return None


def tiles_line(contracts: list[Contract]) -> bool:
    """True if the intervals, sorted, cover (-inf, inf) edge to edge."""
    cs = sorted(contracts, key=lambda c: (-math.inf if c.lo is None else c.lo))
    if not cs or cs[0].lo is not None or cs[-1].hi is not None:
        return False
    for a, b in zip(cs, cs[1:]):
        if a.hi is None or b.lo is None or a.hi != b.lo:
            return False
    return True


def _fmt(x: float) -> str:
    if abs(x) >= 1e9:
        return f"{x / 1e9:g}B"
    if abs(x) >= 1e6:
        return f"{x / 1e6:g}M"
    if abs(x) >= 1000:
        return f"{x:,.0f}"
    return f"{x:g}"


def build_numeric(contracts: list[Contract], *, mutex: bool, exactly_one: bool):
    """Worlds over the real line for contracts of the form lo < X < hi.

    Open intervals between breakpoints are unambiguous. At a breakpoint b,
    every contract with an endpoint at b may or may not pay; we enumerate all
    assignments, keeping only those the venue's structure allows (at most one
    YES if the venue declares the outcomes mutually exclusive, exactly one if
    they also tile the line).
    Returns (world labels, payoff rows per contract) or None if inconsistent.
    """
    pts = sorted({v for c in contracts for v in (c.lo, c.hi) if v is not None})
    worlds: list[tuple[str, tuple[int, ...]]] = []

    def inside_open(c: Contract, u: float, v: float) -> int:
        lo_ok = c.lo is None or c.lo <= u
        hi_ok = c.hi is None or c.hi >= v
        return int(lo_ok and hi_ok)

    edges = [-math.inf] + pts + [math.inf]
    for u, v in zip(edges, edges[1:]):
        row = tuple(inside_open(c, u, v) for c in contracts)
        if mutex and sum(row) > 1:
            return None  # venue says exclusive but intervals overlap: bad parse
        lab = (
            f"< {_fmt(v)}" if u == -math.inf else f"> {_fmt(u)}" if v == math.inf else f"{_fmt(u)} – {_fmt(v)}"
        )
        worlds.append((lab, row))
        if v == math.inf:
            break
        # point world(s) at v
        b = v
        fixed, amb = [], []
        for i, c in enumerate(contracts):
            if c.lo == b or c.hi == b:
                amb.append(i)
                fixed.append(0)
            else:
                lo_ok = c.lo is None or c.lo < b
                hi_ok = c.hi is None or c.hi > b
                fixed.append(int(lo_ok and hi_ok))
        if len(amb) > 12:
            return None
        for bits in itertools.product((0, 1), repeat=len(amb)):
            r = list(fixed)
            for i, bit in zip(amb, bits):
                r[i] = bit
            s = sum(r)
            if mutex and s > 1:
                continue
            if exactly_one and s != 1:
                continue
            worlds.append((f"= {_fmt(b)}" + ("" if not amb else f" (reading {''.join(map(str, bits))})"), tuple(r)))
    return _dedupe(worlds, len(contracts))


def build_mutex(contracts: list[Contract], *, exhaustive: bool):
    worlds = []
    n = len(contracts)
    for i, c in enumerate(contracts):
        worlds.append((c.label, tuple(int(j == i) for j in range(n))))
    if not exhaustive:
        worlds.append(("none of the listed", tuple([0] * n)))
    return _dedupe(worlds, n)


def build_date(contracts: list[Contract]):
    """'X happens by d' contracts: worlds are the gaps between deadlines."""
    order = sorted(range(len(contracts)), key=lambda i: contracts[i].deadline)
    ds = sorted({c.deadline for c in contracts})
    worlds = []
    prev = None
    for d in ds:
        row = tuple(int(contracts[i].deadline >= d) for i in range(len(contracts)))
        worlds.append((f"by {d[:10]}" if prev is None else f"{prev[:10]} – {d[:10]}", row))
        prev = d
    worlds.append((f"after {prev[:10]} or never", tuple([0] * len(contracts))))
    del order
    return _dedupe(worlds, len(contracts))


def _dedupe(worlds, n):
    seen = {}
    for lab, row in worlds:
        if row not in seen or (seen[row].startswith("= ") and not lab.startswith("= ")):
            seen[row] = lab
    labels = list(seen.values())
    rows = list(seen.keys())
    payoff = [[rows[w][i] for w in range(len(rows))] for i in range(n)]
    return labels, payoff


# ------------------------------------------------------------------- dates ---

_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_RX_DATE = re.compile(
    rf"\b(?:by|before|on or before|prior to)\s+(?:the\s+)?(?:end\s+of\s+)?"
    rf"(?:(?:{_MONTHS})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|(?:{_MONTHS})(?:\s+\d{{4}})?|\d{{4}}|(?:the\s+)?year|Q[1-4](?:\s+\d{{4}})?)",
    re.I,
)


def date_template(question: str) -> Optional[str]:
    m = _RX_DATE.search(question)
    if not m:
        return None
    return question[: m.start()] + "{D}" + question[m.end():]
