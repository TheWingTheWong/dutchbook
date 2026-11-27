"""Hand-checked equivalences across venues: one world space, two order books.

Only questions whose resolution both venues tie to the same public fact are
linked here. Today that is the FOMC rate decision at a scheduled meeting:
Kalshi's KXFEDDECISION-<YYMON> buckets and Polymarket's "Fed Decision in
<Month>?" buckets both settle on the target range in that meeting's
statement.

Worlds: cut of 50+ bps, cut 25, hold, hike 25, hike 50+, and "a move that is
not a multiple of 25 bps". In that last world the venues' bucket rules could
disagree, so every contract is marked unknown there (neither leg is counted
as paying).
"""

from __future__ import annotations

import re

from .model import Group
from .venues import kalshi, polymarket

WORLDS = ["cut 50+ bps", "cut 25 bps", "hold", "hike 25 bps", "hike 50+ bps", "a move off the 25 bps grid"]
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}
_KMON = {k: i for i, k in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}

# which of the first five worlds each bucket pays in
_K_BUCKET = {"C26": (1, 0, 0, 0, 0), "C25": (0, 1, 0, 0, 0), "H0": (0, 0, 1, 0, 0), "H25": (0, 0, 0, 1, 0), "H26": (0, 0, 0, 0, 1)}
_P_BUCKET = [
    (re.compile(r"^50\+ bps decrease$", re.I), (1, 0, 0, 0, 0)),
    (re.compile(r"^25 bps decrease$", re.I), (0, 1, 0, 0, 0)),
    (re.compile(r"^25\+ bps decrease$", re.I), (1, 1, 0, 0, 0)),
    (re.compile(r"^no change$", re.I), (0, 0, 1, 0, 0)),
    (re.compile(r"^25 bps increase$", re.I), (0, 0, 0, 1, 0)),
    (re.compile(r"^25\+ bps increase$", re.I), (0, 0, 0, 1, 1)),
    (re.compile(r"^50\+ bps increase$", re.I), (0, 0, 0, 0, 1)),
]


def _row(bucket):
    # off the 25 bps grid, either venue could round a small move to any bucket
    # (including "hold"), so nothing is assumed there
    return list(bucket) + [-1]


def fed_groups(snap: dict) -> list[Group]:
    if "kalshi" not in snap["venues"] or "polymarket" not in snap["venues"]:
        return []
    kraw, praw = snap["venues"]["kalshi"], snap["venues"]["polymarket"]
    kal = {}
    for ev in kraw["events"]:
        m = re.match(r"^KXFEDDECISION-(\d\d)([A-Z]{3})$", ev.get("event_ticker") or "")
        if m and m.group(2) in _KMON:
            kal[(2000 + int(m.group(1)), _KMON[m.group(2)])] = ev
    out = []
    for ev in praw["events"]:
        if not re.match(r"^Fed Decision in \w+\??$", ev.get("title") or "", re.I):
            continue
        live = [mk for mk in ev.get("markets") or [] if polymarket._tradeable(mk)]
        if not live:
            continue
        mm = re.search(r"after the (\w+) (\d{4}) meeting", live[0].get("question") or "", re.I)
        if not mm or mm.group(1).lower() not in _MONTHS:
            continue
        key = (int(mm.group(2)), _MONTHS[mm.group(1).lower()])
        kev = kal.get(key)
        if kev is None:
            continue
        cs = []
        for mk in live:
            c = polymarket._contract(ev, mk)
            bucket = next((b for rx, b in _P_BUCKET if rx.match(c.label if c else "")), None) if c else None
            if c is None or bucket is None:
                cs = []
                break
            c.payoff = _row(bucket)
            c.label = f"Polymarket: {c.label}"
            cs.append(c)
        kcs = []
        for mk in kev.get("markets") or []:
            if mk.get("status") != "active":
                continue
            suf = mk["ticker"].rsplit("-", 1)[-1]
            if suf not in _K_BUCKET:
                kcs = []
                break
            c = kalshi._contract(kraw, kev, mk)
            c.payoff = _row(_K_BUCKET[suf])
            c.label = f"Kalshi: {c.label}"
            kcs.append(c)
        if not cs or not kcs:
            continue
        g = Group(
            venue="cross", key=f"x:fed:{key[0]}-{key[1]:02d}", kind="cross",
            title=f"FOMC decision, {mm.group(1).title()} {key[0]}: Kalshi and Polymarket together",
            url=f"https://polymarket.com/event/{ev.get('slug')}", worlds=list(WORLDS), contracts=cs + kcs,
            end_date=ev.get("endDate"), category="Fed",
            volume24h=float(ev.get("volume24hr") or 0), volume=float(ev.get("volume") or 0),
        )
        g.notes.append("links Kalshi and Polymarket buckets that settle on the same FOMC statement")
        out.append(g)
    return out
