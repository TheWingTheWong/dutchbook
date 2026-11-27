"""Kalshi: public trade API v2. No key needed for market data."""

from __future__ import annotations

import re
import zlib
from collections import defaultdict

from ..http import get_json, pmap
from ..model import ONE, ZERO, Contract, FeeModel, Group, Level, frac
from ..structure import build_mutex, build_numeric, tiles_line

API = "https://api.elections.kalshi.com/trade-api/v2"
NUMERIC = {"between", "greater", "less", "greater_or_equal", "less_or_equal"}


def fetch_raw(log=print) -> dict:
    events, cursor, page = [], "", 0
    while True:
        url = f"{API}/events?status=open&with_nested_markets=true&limit=200"
        if cursor:
            url += f"&cursor={cursor}"
        d = get_json(url)
        events.extend(d.get("events", []))
        page += 1
        if page % 10 == 0:
            log(f"  kalshi: {len(events)} events")
        cursor = d.get("cursor")
        if not cursor or not d.get("events"):
            break
    log(f"  kalshi: {len(events)} events")
    series = get_json(f"{API}/series").get("series", [])
    fees = {
        s["ticker"]: {"fee_type": s.get("fee_type"), "fee_multiplier": s.get("fee_multiplier")}
        for s in series
    }
    return {"events": events, "fees": fees, "books": {}}


def _price(v):
    if v in (None, ""):
        return None
    p = frac(v)
    return p if 0 < p < 1 else None


def _fee(raw, series: str) -> FeeModel:
    f = raw["fees"].get(series)
    if not f or f.get("fee_multiplier") is None:
        return FeeModel(frac("0.07"))  # unknown: standard schedule
    return FeeModel(frac("0.07") * frac(f["fee_multiplier"]))


def _contract(raw, ev, m) -> Contract:
    yb = _price(m.get("yes_bid_dollars"))
    ya = _price(m.get("yes_ask_dollars"))
    na = _price(m.get("no_ask_dollars"))
    st = m.get("strike_type")
    lo = hi = None
    if st in NUMERIC:
        fl, cp = m.get("floor_strike"), m.get("cap_strike")
        lo = float(fl) if fl is not None and st in ("between", "greater", "greater_or_equal") else None
        hi = float(cp) if cp is not None and st in ("between", "less", "less_or_equal") else None
    return Contract(
        venue="kalshi",
        id=m["ticker"],
        label=(m.get("yes_sub_title") or m.get("subtitle") or m["ticker"]).strip(),
        question=(m.get("title") or "").strip(),
        url=f"https://kalshi.com/markets/{ev['series_ticker'].lower()}",
        fee=_fee(raw, ev["series_ticker"]),
        yes_bid=yb,
        yes_ask=ya,
        no_ask=na,
        yes_ask_size=frac(m["yes_ask_size_fp"]) if m.get("yes_ask_size_fp") else None,
        no_ask_size=frac(m["yes_bid_size_fp"]) if m.get("yes_bid_size_fp") else None,
        lo=lo,
        hi=hi,
        deadline=m.get("expected_expiration_time") or m.get("close_time"),
        book_token=m["ticker"],
    )


def _numeric_ok(m) -> bool:
    st = m.get("strike_type")
    if st not in NUMERIC:
        return False
    if st == "between":
        return m.get("floor_strike") is not None and m.get("cap_strike") is not None
    if st in ("greater", "greater_or_equal"):
        return m.get("floor_strike") is not None
    return m.get("cap_strike") is not None


_TAIL_NUM = re.compile(r"[\d.]+$")
_NUMS = re.compile(r"\d[\d,]*(?:\.\d+)?")


def variable_key(event_ticker: str, m: dict) -> tuple[str, str]:
    """Which number line a threshold market is on, e.g. ('MINKCOUSINS8', '...: #+')."""
    t = m["ticker"]
    suffix = t[len(event_ticker) + 1 :] if t.startswith(event_ticker + "-") else t
    var = suffix.rsplit("-", 1)[0] if "-" in suffix else _TAIL_NUM.sub("", suffix)
    sub = _NUMS.sub("#", (m.get("yes_sub_title") or ""))
    # one number line = one quantity measured at one moment
    when = f'{m.get("expected_expiration_time") or ""}|{m.get("close_time") or ""}'
    return var, sub, when


def groups_from_raw(raw: dict) -> list[Group]:
    out = []
    for ev in raw["events"]:
        ms_all = ev.get("markets") or []
        ms = [m for m in ms_all if m.get("status") == "active" and m.get("market_type", "binary") == "binary"]
        if len(ms) < 2:
            continue
        if any(m.get("result") == "yes" for m in ms_all):
            continue
        mutex = bool(ev.get("mutually_exclusive"))
        all_live = len(ms) == len([m for m in ms_all if m.get("result") not in ("no",)])
        base = dict(
            venue="kalshi",
            title=ev.get("title") or ev["event_ticker"],
            url=f"https://kalshi.com/markets/{ev['series_ticker'].lower()}",
            end_date=max((m.get("expected_expiration_time") or m.get("close_time") or "") for m in ms) or None,
            category=ev.get("category") or "",
            volume24h=sum(float(m.get("volume_24h_fp") or 0) for m in ms),
            volume=sum(float(m.get("volume_fp") or 0) for m in ms),
        )
        cs = [_contract(raw, ev, m) for m in ms]
        if all(_numeric_ok(m) for m in ms):
            # Kalshi packs several number lines into one event (each player's
            # yards, each team's spread). Split by the ticker's variable part
            # and by the subtitle with its numbers removed; relations are only
            # assumed inside one variable.
            subs = defaultdict(list)
            for c, m in zip(cs, ms):
                subs[variable_key(ev["event_ticker"], m)].append(c)
            for vk, sub in subs.items():
                if len(sub) < 2:
                    continue
                tiled = mutex and all_live and len(subs) == 1 and tiles_line(sub)
                built = build_numeric(sub, mutex=mutex, exactly_one=tiled)
                if built is None:
                    continue
                worlds, pay = built
                for c, row in zip(sub, pay):
                    c.payoff = row
                key = f"k:{ev['event_ticker']}" + (f":{vk[0]}:{zlib.crc32(repr(vk).encode()) % 10**6}" if len(subs) > 1 else "")
                title = base["title"] if len(subs) == 1 else f"{base['title']}: {sub[0].label.split(':')[0]}"
                g = Group(key=key, kind="numeric", worlds=worlds, contracts=sub, **{**base, "title": title})
                if tiled:
                    g.notes.append("brackets tile the line; venue says exactly one resolves YES")
                out.append(g)
        elif mutex:
            worlds, pay = build_mutex(cs, exhaustive=False)
            for c, row in zip(cs, pay):
                c.payoff = row
            out.append(Group(key=f"k:{ev['event_ticker']}", kind="mutex", worlds=worlds, contracts=cs, **base))
    return out


def fetch_books(groups: list[Group], raw: dict) -> None:
    tick = sorted({c.book_token for g in groups for c in g.contracts if c.book_token not in raw["books"]})

    def one(t):
        try:
            return t, get_json(f"{API}/markets/{t}/orderbook")
        except Exception:
            return t, None

    for t, b in pmap(one, tick, workers=6):
        if b is not None:
            raw["books"][t] = b
    attach_books(groups, raw)


def attach_books(groups: list[Group], raw: dict) -> None:
    for g in groups:
        for c in g.contracts:
            b = raw["books"].get(c.book_token)
            if not b:
                continue
            ob = b.get("orderbook_fp") or b.get("orderbook") or {}
            yes_bids = [Level(frac(p), frac(s)) for p, s in (ob.get("yes_dollars") or [])]
            no_bids = [Level(frac(p), frac(s)) for p, s in (ob.get("no_dollars") or [])]
            # to buy YES you lift a NO bid at 1 - p, and vice versa
            c.yes_book = sorted((Level(ONE - lv.price, lv.size) for lv in no_bids), key=lambda lv: lv.price)
            c.no_book = sorted((Level(ONE - lv.price, lv.size) for lv in yes_bids), key=lambda lv: lv.price)
            c.yes_ask = c.yes_book[0].price if c.yes_book else None
            c.no_ask = c.no_book[0].price if c.no_book else None
            c.yes_bid = (ONE - c.no_ask) if c.no_ask is not None else None
