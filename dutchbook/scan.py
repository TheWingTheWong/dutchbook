"""The full pipeline: fetch -> structure -> screen -> size -> verify -> report data."""

from __future__ import annotations

import copy
import datetime as dt
import gzip
import json
import time
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.optimize import linprog

from .model import ONE, ZERO, Group, leg_payoff
from .solver import screen, size_book
from . import crossvenue
from .structure import build_mutex
from .venues import kalshi, polymarket
from .verify import check_certificate, check_portfolio, rationalize

VENUES = {"polymarket": polymarket, "kalshi": kalshi}


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


# ----------------------------------------------------------- snapshots ------

_PM_EVENT_KEYS = ("id", "slug", "title", "negRisk", "enableNegRisk", "negRiskAugmented", "endDate", "volume", "volume24hr")
_PM_MARKET_KEYS = (
    "id", "question", "groupItemTitle", "outcomes", "outcomePrices", "clobTokenIds", "bestBid", "bestAsk",
    "active", "closed", "acceptingOrders", "feesEnabled", "feeSchedule", "orderMinSize", "endDate",
)
_K_EVENT_KEYS = ("event_ticker", "series_ticker", "title", "mutually_exclusive", "category")
_K_MARKET_KEYS = (
    "ticker", "title", "yes_sub_title", "subtitle", "status", "market_type", "result", "strike_type",
    "floor_strike", "cap_strike", "yes_bid_dollars", "yes_ask_dollars", "no_ask_dollars", "no_bid_dollars",
    "yes_bid_size_fp", "yes_ask_size_fp", "expected_expiration_time", "close_time", "volume_fp", "volume_24h_fp",
)


def compact(venue: str, raw: dict) -> dict:
    """Keep only the fields dutchbook reads, so snapshots stay small."""
    if venue == "polymarket":
        evs = []
        for e in raw["events"]:
            if len(e.get("markets") or []) < 2:
                continue  # a lone market has nothing to be inconsistent with
            d = {k: e.get(k) for k in _PM_EVENT_KEYS}
            d["tags"] = [{"label": t.get("label")} for t in (e.get("tags") or [])[:3]]
            d["markets"] = [{k: m.get(k) for k in _PM_MARKET_KEYS} for m in (e.get("markets") or [])]
            evs.append(d)
        return {"events": evs, "books": raw.get("books", {}), "n_events": len(raw["events"])}
    evs = []
    for e in raw["events"]:
        if len(e.get("markets") or []) < 2 and not str(e.get("event_ticker", "")).startswith("KXFEDDECISION"):
            continue
        d = {k: e.get(k) for k in _K_EVENT_KEYS}
        d["markets"] = [{k: m.get(k) for k in _K_MARKET_KEYS} for m in (e.get("markets") or [])]
        evs.append(d)
    used = {e.get("series_ticker") for e in evs}
    fees = {k: v for k, v in raw.get("fees", {}).items() if k in used}
    return {"events": evs, "fees": fees, "books": raw.get("books", {}), "n_events": len(raw["events"])}


def save_snapshot(path: Path, snap: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(snap, f, separators=(",", ":"))


def load_snapshot(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------- incoherence -----


def incoherence(group: Group):
    """Chebyshev distance (in probability) from the YES mids to coherence.

    min over probability vectors q of max_j |E_q[YES_j] - mid_j|. Zero means
    some single probability distribution reproduces every mid price at once.
    Also returns that closest q, which is the market's own forecast with the
    contradictions taken out.
    """
    rows = [(leg_payoff(c.payoff, "YES"), float(c.mid)) for c in group.contracts if c.mid is not None]
    if len(rows) < 2:
        return None, None
    W = len(group.worlds)
    A = np.array([r[0] for r in rows], dtype=float)
    m = np.array([r[1] for r in rows])
    n = len(rows)
    # vars [q, e]; min e  s.t.  A q - m <= e,  m - A q <= e
    obj = np.zeros(W + 1); obj[-1] = 1
    A_ub = np.vstack([np.hstack([A, -np.ones((n, 1))]), np.hstack([-A, -np.ones((n, 1))])])
    b_ub = np.concatenate([m, -m])
    res = linprog(obj, A_ub=A_ub, b_ub=b_ub, A_eq=np.hstack([np.ones((1, W)), [[0]]]), b_eq=[1],
                  bounds=[(0, None)] * W + [(0, None)], method="highs")
    if res.status != 0:
        return None, None
    return float(res.fun), [float(v) for v in res.x[:W]]


# ------------------------------------------------------------- pipeline -----


def complete_variant(g: Group) -> Group | None:
    """Same mutex group, assuming the listed outcomes are the only ones."""
    if g.kind != "mutex" or "none of the listed" not in g.worlds:
        return None
    h = copy.copy(g)
    h.contracts = [copy.copy(c) for c in g.contracts]
    worlds, pay = build_mutex(h.contracts, exhaustive=True)
    for c, row in zip(h.contracts, pay):
        c.payoff = row
    h.worlds = worlds
    h.key = g.key + ":if-complete"
    h.exhaustive_assumed = True
    h.notes = list(g.notes) + ["assumes one listed outcome must happen"]
    return h


def years_to(end: str | None) -> float | None:
    if not end:
        return None
    try:
        t = dt.datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    y = (t - dt.datetime.now(dt.timezone.utc)).total_seconds() / (365.25 * 86400)
    return max(y, 1 / 365.25 / 24)


def certify(g: Group, sc) -> dict:
    """Exact certificate check; tries coarser rationalisations if tight."""
    for den in (10**9, 10**6, 10**4, 10**3, 10**2):
        q = rationalize(sc.q, den)
        chk = check_certificate(g, q, sc.legs, sc.costs)
        if chk.ok:
            return {"ok": True, "slack": str(chk.worst_slack), "slack_f": float(chk.worst_slack), "tight_leg": chk.worst_leg,
                    "q": [str(v) for v in q]}
    return {"ok": False, "slack": str(chk.worst_slack), "slack_f": float(chk.worst_slack), "tight_leg": chk.worst_leg}


def fills_json(fills):
    return [
        {"contract": f.contract.id, "label": f.contract.label, "side": f.side, "price": str(f.price),
         "shares": str(f.shares), "fee_rate": str(f.contract.fee.rate)}
        for f in fills
    ]


def venue_slice(g: Group, v: str) -> Group | None:
    """The same group restricted to one venue's contracts (same objects)."""
    cs = [c for c in g.contracts if c.venue == v]
    if not cs:
        return None
    h = copy.copy(g)
    h.contracts = cs
    return h


def attach(g: Group, snap: dict) -> None:
    for v in {c.venue for c in g.contracts}:
        if v in snap["venues"]:
            VENUES[v].attach_books([venue_slice(g, v)], snap["venues"][v])


def unique_keys(gs: list[Group]) -> list[Group]:
    """Group keys must be unique so `verify` can find each one again."""
    seen: dict[str, int] = {}
    for g in gs:
        n = seen.get(g.key, 0)
        seen[g.key] = n + 1
        if n:
            g.key = f"{g.key}~{n}"
    return gs


def all_groups(snap: dict, venues) -> list[Group]:
    """Rebuild every group (and its if-complete variant) from a snapshot."""
    gs = []
    for v in venues:
        gs.extend(VENUES[v].groups_from_raw(snap["venues"][v]))
    gs.extend(crossvenue.fed_groups(snap))
    unique_keys(gs)
    return gs + [h for h in (complete_variant(g) for g in gs) if h is not None]


def run(snap: dict | None = None, *, venues=("polymarket", "kalshi"), log=print, fetch_books=True):
    t0 = time.time()
    fetched = snap is None
    if snap is None:
        snap = {"taken_at": now_iso(), "venues": {}}
        for v in venues:
            log(f"fetching {v} ...")
            snap["venues"][v] = compact(v, VENUES[v].fetch_raw(log=log))
    taken_at = snap["taken_at"]

    groups: list[Group] = []
    for v in venues:
        gs = VENUES[v].groups_from_raw(snap["venues"][v])
        log(f"{v}: {len(gs)} related-contract groups")
        groups.extend(gs)

    xs = crossvenue.fed_groups(snap)
    log(f"cross-venue: {len(xs)} linked groups")
    groups.extend(xs)
    unique_keys(groups)

    # Polymarket's listing quotes are cached; screen on the live CLOB instead
    if "polymarket" in venues and fetched and fetch_books:
        pm = [sl for g in groups if (sl := venue_slice(g, "polymarket"))]
        log(f"fetching live polymarket order books for {len(pm)} groups ...")
        polymarket.fetch_books(pm, snap["venues"]["polymarket"])
        snap["books_at"] = now_iso()
    for g in groups:
        attach(g, snap)

    variants = [h for h in (complete_variant(g) for g in groups) if h is not None]
    every = groups + variants

    results = []
    candidates = []
    for g in every:
        if len(g.instruments()) == 0:
            continue
        pre = screen(g, fees=False)
        post = screen(g, fees=True)
        inc, qmid = incoherence(g) if not g.exhaustive_assumed else (None, None)
        r = {
            "key": g.key, "venue": g.venue, "title": g.title, "kind": g.kind, "url": g.url,
            "category": g.category, "end_date": g.end_date, "n_contracts": len(g.contracts),
            "n_worlds": len(g.worlds), "volume24h": g.volume24h, "volume": g.volume,
            "conditional": g.exhaustive_assumed, "notes": [n for n in g.notes if n],
            "prefee": pre.status, "prefee_margin": pre.margin,
            "status": post.status, "margin": post.margin,
            "incoherence": inc,
        }
        if post.status == "coherent":
            r["certificate"] = certify(g, post)
            if not r["certificate"]["ok"]:  # solver said coherent, exact check disagrees
                r["status"] = "arb"
                candidates.append((g, r))
        else:
            candidates.append((g, r))
        r["_g"] = g
        r["_qmid"] = qmid
        results.append(r)

    log(f"screened {len(results)} groups; {len(candidates)} show a top-of-book Dutch book after fees")

    # live books for candidates, then exact sizing
    if candidates and fetch_books and fetched:
        for v in venues:
            gs = [s for g, _ in candidates if (s := venue_slice(g, v))]
            if gs:
                log(f"fetching {v} order books for {len(gs)} groups ...")
                VENUES[v].fetch_books(gs, snap["venues"][v])
    for g, r in candidates:
        attach(g, snap)
        has_books = any(c.yes_book is not None or c.no_book is not None for c in g.contracts)
        if not has_books:
            r["sized"] = {"ok": False, "reason": "no order book in snapshot"}
            continue
        fresh = screen(g, fees=True)
        r["book_status"] = fresh.status
        r["book_margin"] = fresh.margin
        if fresh.status == "coherent" and certify(g, fresh)["ok"]:
            r["certificate"] = certify(g, fresh)
            r["sized"] = {"ok": False, "reason": "gone on the live book (quote was stale)"}
            continue
        fills = size_book(g)
        if not fills:
            r["sized"] = {"ok": False, "reason": "no whole-share size survives fees and minimums"}
            continue
        chk = check_portfolio(g, fills)
        r["worlds_labels"] = g.worlds
        yrs = years_to(g.end_date)
        ret = float(chk.profit / chk.cost) if chk.cost > 0 else None
        r["sized"] = {
            "ok": chk.ok, "fills": fills_json(fills), "cost": str(chk.cost), "fees": str(chk.fees),
            "worst_payout": str(chk.worst_payout), "worst_world": chk.worst_world,
            "best_payout": str(chk.best_payout), "profit": str(chk.profit),
            "profit_f": float(chk.profit), "cost_f": float(chk.cost), "return": ret,
            "apr": (ret / yrs if (ret is not None and yrs) else None), "years": yrs,
            "payouts": [str(p) for p in chk.payouts], "problems": chk.problems,
            "fee_model": chk.fee_model,
        }

    # snapshots keep full depth only where sizing needed it; elsewhere the top
    # level is all the screen and the certificate read
    deep = {c.book_token for g, _ in candidates for c in g.contracts}
    pmb = snap["venues"].get("polymarket", {}).get("books", {})
    for tok, b in pmb.items():
        if tok not in deep:
            b["bids"], b["asks"] = b.get("bids", [])[:1], b.get("asks", [])[:1]

    meta = {
        "taken_at": taken_at, "books_at": snap.get("books_at"), "seconds": round(time.time() - t0, 1),
        "venues": list(venues),
        "events": {v: snap["venues"][v].get("n_events", len(snap["venues"][v]["events"])) for v in venues},
    }
    return snap, meta, results


def to_public(meta, results, forecasts) -> dict:
    out = []
    for r in results:
        d = {k: v for k, v in r.items() if not k.startswith("_")}
        out.append(d)
    return {"meta": meta, "groups": out, "forecasts": forecasts}


def page_data(pub: dict) -> dict:
    """The slice of results the page needs (the full file is for `verify`)."""
    gs = pub["groups"]
    strict = [g for g in gs if not g["conditional"]]
    books = [g for g in strict if g.get("sized", {}).get("ok")]
    cond = [
        {k: g[k] for k in ("title", "venue", "url", "n_contracts", "sized")}
        for g in gs if g["conditional"] and g.get("sized", {}).get("ok")
    ]
    for c in cond:
        c["sized"] = {k: c["sized"][k] for k in ("cost_f", "worst_payout", "profit_f")}
    pre = [g for g in strict if g["prefee"] == "arb"]
    best = max(pre, key=lambda g: g["prefee_margin"], default=None)
    return {
        "meta": pub["meta"],
        "stats": {
            "groups": len(strict),
            "certified": sum(1 for g in strict if g.get("certificate", {}).get("ok")),
            "tight": sum(1 for g in strict if g.get("certificate", {}).get("ok") and g["certificate"]["slack_f"] < 0.005),
            "prefee": len(pre),
            "kinds": {k: sum(1 for g in strict if g["kind"] == k) for k in ("mutex", "numeric", "date", "cross")},
        },
        "books": books,
        "cond": cond,
        "best_prefee": best and {k: best[k] for k in ("title", "venue", "prefee_margin")},
        "incoherence": [round(g["incoherence"], 5) for g in strict if g.get("incoherence") is not None],
        "forecasts": pub["forecasts"],
    }
