"""Polymarket: Gamma API for events, CLOB API for order books. No key needed."""

from __future__ import annotations

import json
import re
import sys
import zlib
from collections import defaultdict

from ..http import get_json, pmap
from ..model import ONE, ZERO, Contract, FeeModel, Group, Level, frac
from ..structure import build_date, build_mutex, build_numeric, date_template, parse_range, tiles_line

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
BOOK_DEPTH = 20  # levels kept per side in snapshots
# "by D" questions about a state that can flip back are not monotone in D
_STATE = re.compile(
    r"\b(no longer|still|remain|in office|under .{0,30}control|control of|hold(?:s|ing)? |be (?:the|in|out|above|below|under|over|at)\b|be [A-Z]|leader of)",
    re.I,
)
_OTHER = re.compile(r"^(other|others|another|someone else|none of (the )?above|any other.*|field)$", re.I)


def fetch_raw(log=print) -> dict:
    events, cursor, page = [], None, 0
    while True:
        url = f"{GAMMA}/events/keyset?closed=false&limit=100"
        if cursor:
            url += f"&after_cursor={cursor}"
        d = get_json(url)
        events.extend(d.get("events", []))
        page += 1
        if page % 20 == 0:
            log(f"  polymarket: {len(events)} events")
        cursor = d.get("next_cursor")
        if not cursor or not d.get("events"):
            break
    log(f"  polymarket: {len(events)} events")
    return {"events": events, "books": {}}


def _loads(v, default):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return v if v is not None else default


def _contract(ev: dict, m: dict) -> Contract | None:
    if _loads(m.get("outcomes"), []) != ["Yes", "No"]:
        return None
    toks = _loads(m.get("clobTokenIds"), [])
    if len(toks) != 2:
        return None
    rate, expo = ZERO, frac(1)
    if m.get("feesEnabled"):
        fs = m.get("feeSchedule") or {}
        rate = frac(fs.get("rate", "0.05"))  # unknown schedule: assume the top tier
        expo = frac(fs.get("exponent", 1))
    bid, ask = m.get("bestBid"), m.get("bestAsk")
    yes_bid = frac(bid) if bid not in (None, "", 0) else None
    yes_ask = frac(ask) if ask not in (None, "", 0) else None
    if yes_ask is not None and yes_ask >= 1:
        yes_ask = None
    return Contract(
        venue="polymarket",
        id=str(m.get("id")),
        label=(m.get("groupItemTitle") or m.get("question") or "").strip(),
        question=(m.get("question") or "").strip(),
        url=f"https://polymarket.com/event/{ev.get('slug')}",
        fee=FeeModel(rate, exponent=expo, maybe_in_shares=True),
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_ask=(ONE - yes_bid) if yes_bid is not None else None,
        # the docs call orderMinSize a USDC amount; older behaviour treated it as
        # shares. Require both.
        min_order=frac(m.get("orderMinSize") or 1),
        min_value=frac(m.get("orderMinSize") or 0),
        book_token=str(toks[0]),
        deadline=m.get("endDate"),
    )


def _tradeable(m: dict) -> bool:
    return bool(m.get("active")) and not m.get("closed") and m.get("acceptingOrders", True)


def groups_from_raw(raw: dict) -> list[Group]:
    groups: list[Group] = []
    for ev in raw["events"]:
        ms = ev.get("markets") or []
        if len(ms) < 2:
            continue
        # a market already resolved YES ends the event; resolved-NO ones drop out
        decided = False
        live, dropped_unknown = [], 0
        for m in ms:
            if _tradeable(m):
                live.append(m)
                continue
            prices = _loads(m.get("outcomePrices"), [])
            if m.get("closed") and prices[:1] == ["1"]:
                decided = True
            elif m.get("closed") and prices[:1] == ["0"]:
                pass
            else:
                dropped_unknown += 1
        if decided or len(live) < 2:
            continue
        cs = [c for c in (_contract(ev, m) for m in live) if c is not None]
        if len(cs) < 2:
            continue
        # a live market we can't read is still an outcome that can happen
        dropped_unknown += len(live) - len(cs)
        base = dict(
            venue="polymarket",
            title=ev.get("title") or "",
            url=f"https://polymarket.com/event/{ev.get('slug')}",
            end_date=ev.get("endDate"),
            category=",".join(t.get("label", "") for t in (ev.get("tags") or [])[:3]),
            volume24h=float(ev.get("volume24hr") or 0),
            volume=float(ev.get("volume") or 0),
        )
        neg = bool(ev.get("negRisk") or ev.get("enableNegRisk"))
        augmented = bool(ev.get("negRiskAugmented"))

        # 1) numeric: every market is "<var> {R}" with one shared template
        parsed = [parse_range(c.question) for c in cs]
        if all(parsed):
            fams = defaultdict(list)
            for c, p in zip(cs, parsed):
                c.lo, c.hi = p[2], p[3]
                fams[(p[0], p[1], c.deadline)].append(c)
            # bracket events use different comparator words but one variable:
            # merge all "level" templates if the venue says they are exclusive
            if neg and all(p[1] == "level" for p in parsed):
                fams = defaultdict(list)
                for c in cs:
                    fams[("*", "level", c.deadline)].append(c)
            for (tmpl, fam, _when), sub in fams.items():
                if len(sub) < 2:
                    continue
                # "exactly one" only if this sub-ladder is the whole event
                tiled = (neg and not augmented and dropped_unknown == 0 and len(fams) == 1
                         and len(sub) == len(live) and tiles_line(sub))
                built = build_numeric(sub, mutex=neg, exactly_one=tiled)
                if built is None:
                    continue
                worlds, pay = built
                for c, row in zip(sub, pay):
                    c.payoff = row
                g = Group(key=f"pm:{ev.get('id')}:{fam}:{zlib.crc32(repr((tmpl, _when)).encode()) % 10**6}", kind="numeric", worlds=worlds, contracts=sub, **base)
                g.notes.append("brackets tile the line; venue says exactly one resolves YES" if tiled else "")
                groups.append(g)
            continue

        # 2) date ladder: "X by {D}" with one shared template
        tmpls = [date_template(c.question) for c in cs]
        if (not neg and all(tmpls) and len(set(tmpls)) == 1 and all(c.deadline for c in cs)
                and not any(_STATE.search(c.question) for c in cs)):
            if len({c.deadline for c in cs}) == len(cs):
                worlds, pay = build_date(cs)
                for c, row in zip(cs, pay):
                    c.payoff = row
                groups.append(Group(key=f"pm:{ev.get('id')}:date", kind="date", worlds=worlds, contracts=cs, **base))
            continue

        # 3) mutually exclusive outcomes (neg-risk events)
        if neg:
            has_other = any(_OTHER.match(c.label or "") for c in cs)
            exhaustive = has_other and not augmented and dropped_unknown == 0
            worlds, pay = build_mutex(cs, exhaustive=exhaustive)
            for c, row in zip(cs, pay):
                c.payoff = row
            g = Group(key=f"pm:{ev.get('id')}:mutex", kind="mutex", worlds=worlds, contracts=cs, **base)
            if exhaustive:
                g.notes.append("has an 'Other' outcome, so the list is complete")
            groups.append(g)
    return groups


def fetch_books(groups: list[Group], raw: dict) -> None:
    toks = sorted({c.book_token for g in groups for c in g.contracts if c.book_token})
    need = [t for t in toks if t not in raw["books"]]
    for i in range(0, len(need), 50):
        chunk = need[i : i + 50]
        if i and i % 5000 == 0:
            print(f"  polymarket books: {i}/{len(need)}", file=sys.stderr)
        try:
            res = get_json(f"{CLOB}/books", data=[{"token_id": t} for t in chunk])
        except Exception as e:  # fall back to one by one
            print(f"  /books batch failed ({e}); fetching singly", file=sys.stderr)
            res = pmap(lambda t: get_json(f"{CLOB}/book?token_id={t}"), chunk, workers=6)
        for b in res or []:
            bids = sorted(b.get("bids") or [], key=lambda x: -float(x["price"]))[:BOOK_DEPTH]
            asks = sorted(b.get("asks") or [], key=lambda x: float(x["price"]))[:BOOK_DEPTH]
            raw["books"][str(b.get("asset_id"))] = {"bids": bids, "asks": asks}
    attach_books(groups, raw)


def attach_books(groups: list[Group], raw: dict) -> None:
    for g in groups:
        for c in g.contracts:
            b = raw["books"].get(c.book_token)
            if not b:
                continue
            asks = [Level(frac(x["price"]), frac(x["size"])) for x in b.get("asks", [])]
            bids = [Level(frac(x["price"]), frac(x["size"])) for x in b.get("bids", [])]
            c.yes_book = sorted(asks, key=lambda lv: lv.price)
            c.no_book = sorted((Level(ONE - lv.price, lv.size) for lv in bids), key=lambda lv: lv.price)
            # the book is fresher than Gamma's cached quote
            c.yes_ask = c.yes_book[0].price if c.yes_book else None
            c.no_ask = c.no_book[0].price if c.no_book else None
            c.yes_bid = (ONE - c.no_ask) if c.no_ask is not None else None
