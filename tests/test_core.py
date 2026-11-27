from fractions import Fraction as F

import pytest

from dutchbook.model import Contract, FeeModel, Group, Level
from dutchbook.scan import certify
from dutchbook.solver import screen, size_book
from dutchbook.structure import build_date, build_mutex, build_numeric, parse_range, tiles_line
from dutchbook.verify import check_portfolio


def C(label, bid, ask, rate="0", lo=None, hi=None, deadline=None, depth=100):
    bid = F(bid) if bid is not None else None
    ask = F(ask) if ask is not None else None
    c = Contract(
        venue="test", id=label, label=label, question=label, url="", fee=FeeModel(F(rate)),
        yes_bid=bid, yes_ask=ask, no_ask=(1 - bid) if bid is not None else None,
        lo=lo, hi=hi, deadline=deadline,
    )
    c.yes_book = [Level(ask, F(depth))] if ask is not None else []
    c.no_book = [Level(1 - bid, F(depth))] if bid is not None else []
    return c


def group(cs, worlds, pay, kind="mutex"):
    for c, row in zip(cs, pay):
        c.payoff = row
    return Group(venue="test", key="g", title="t", kind=kind, url="", worlds=worlds, contracts=cs)


# ------------------------------------------------------------- structure ---

def test_parse_range_variants():
    assert parse_range("Will the price of Bitcoin be between $50,000 and $52,000 on November 27?")[2:] == (50000, 52000)
    assert parse_range("Will the price of Bitcoin be less than $50,000 on November 27?")[2:] == (None, 50000)
    assert parse_range("Will the price of Bitcoin be greater than $68,000 on November 27?")[2:] == (68000, None)
    t, fam, lo, hi = parse_range("Will Bitcoin reach $150k by December 31?")
    assert (fam, lo, hi) == ("max", 150000, None)
    t2, fam2, lo2, hi2 = parse_range("Will Bitcoin dip to $40k by December 31?")
    assert (fam2, lo2, hi2) == ("min", None, 40000)
    assert parse_range("Who will win the election?") is None


def test_brackets_tile_and_exactly_one():
    cs = [C("a", "0.1", "0.2", hi=10), C("b", "0.1", "0.2", lo=10, hi=20), C("c", "0.1", "0.2", lo=20)]
    assert tiles_line(cs)
    worlds, pay = build_numeric(cs, mutex=True, exactly_one=True)
    cols = list(zip(*pay))
    assert all(sum(col) == 1 for col in cols), "every world pays exactly one bracket"
    assert len(worlds) == 3  # boundary readings collapse into the interval worlds


def test_ladder_boundaries_are_ambiguous_not_assumed():
    # "above 10" and "above 20": at exactly 10 the first may or may not pay
    cs = [C("a10", "0.5", "0.6", lo=10), C("a20", "0.2", "0.3", lo=20)]
    worlds, pay = build_numeric(cs, mutex=False, exactly_one=False)
    cols = set(zip(*pay))
    assert cols == {(0, 0), (1, 0), (1, 1)}  # never (0,1): a20 implies a10


def test_mutex_none_world():
    cs = [C("x", "0.3", "0.4"), C("y", "0.3", "0.4")]
    worlds, pay = build_mutex(cs, exhaustive=False)
    assert worlds[-1] == "none of the listed" and len(worlds) == 3


def test_date_ladder():
    cs = [C("mar", "0.2", "0.3", deadline="2027-03-31"), C("jun", "0.4", "0.5", deadline="2027-06-30")]
    worlds, pay = build_date(cs)
    assert set(zip(*pay)) == {(1, 1), (0, 1), (0, 0)}


# ---------------------------------------------------------------- solver ---

def test_sum_of_yes_below_one_is_a_dutch_book():
    cs = [C("a", "0.25", "0.30"), C("b", "0.25", "0.30"), C("c", "0.25", "0.30")]
    worlds, pay = build_mutex(cs, exhaustive=True)
    g = group(cs, worlds, pay)
    sc = screen(g, fees=False)
    assert sc.status == "arb" and sc.margin == pytest.approx(1 / 0.9 - 1, rel=1e-6)
    fills = size_book(g)
    chk = check_portfolio(g, fills)
    assert chk.ok and chk.profit == F(100) - F(90)  # 100 of each at 0.30


def test_none_world_kills_the_naive_arb():
    cs = [C("a", "0.25", "0.30"), C("b", "0.25", "0.30"), C("c", "0.25", "0.30")]
    worlds, pay = build_mutex(cs, exhaustive=False)
    g = group(cs, worlds, pay)
    sc = screen(g, fees=False)
    assert sc.status == "coherent"
    assert certify(g, sc)["ok"]


def test_sum_of_no_is_a_dutch_book_even_without_completeness():
    # yes bids sum to 1.2, so the NO legs cost 3 - 1.2 = 1.8 and pay >= 2
    cs = [C("a", "0.40", "0.45"), C("b", "0.40", "0.45"), C("c", "0.40", "0.45")]
    worlds, pay = build_mutex(cs, exhaustive=False)
    g = group(cs, worlds, pay)
    sc = screen(g, fees=False)
    assert sc.status == "arb"
    chk = check_portfolio(g, size_book(g))
    assert chk.ok and chk.worst_payout == 200 and chk.cost == F(180)


def test_ladder_inversion():
    # P(X > 20) priced above P(X > 10): buy YES a10, NO a20
    cs = [C("a10", "0.30", "0.35", lo=10), C("a20", "0.45", "0.50", lo=20)]
    worlds, pay = build_numeric(cs, mutex=False, exactly_one=False)
    g = group(cs, worlds, pay, kind="numeric")
    assert screen(g, fees=False).status == "arb"
    chk = check_portfolio(g, size_book(g))
    assert chk.ok  # cost 0.35 + 0.55 = 0.90, pays >= 1


def test_fees_can_close_a_thin_arb():
    cs = [C("a", "0.49", "0.495", rate="0.07"), C("b", "0.49", "0.495", rate="0.07")]
    worlds, pay = build_mutex(cs, exhaustive=True)
    g = group(cs, worlds, pay)
    assert screen(g, fees=False).status == "arb"  # 0.99 < 1
    assert screen(g, fees=True).status == "coherent"  # + 2 * 0.07*.495*.505 > 0.01


def test_fee_rounding_is_charged_in_verification():
    fm = FeeModel(F("0.07"))
    assert fm.fill_fee(F(1), F("0.5")) == F("0.02")  # 0.0175 rounds up
    assert fm.fill_fee(F(100), F("0.5")) == F("1.75")


def test_verifier_rejects_overfills_and_losses():
    cs = [C("a", "0.25", "0.30", depth=10), C("b", "0.25", "0.30", depth=10)]
    worlds, pay = build_mutex(cs, exhaustive=True)
    g = group(cs, worlds, pay)
    from dutchbook.solver import Fill
    bad = check_portfolio(g, [Fill(cs[0], "YES", F("0.30"), F(11)), Fill(cs[1], "YES", F("0.30"), F(11))])
    assert not bad.ok and bad.problems
    lose = check_portfolio(g, [Fill(cs[0], "YES", F("0.30"), F(5))])
    assert not lose.ok and lose.profit < 0


def test_certificate_exact_when_tight():
    # yes ask + no ask == 1 exactly (zero fee): no strict arb, tight certificate
    cs = [C("a", "0.40", "0.60"), C("b", "0.40", "0.60")]
    worlds, pay = build_mutex(cs, exhaustive=True)
    g = group(cs, worlds, pay)
    sc = screen(g, fees=False)
    assert sc.status == "coherent"
    cert = certify(g, sc)
    assert cert["ok"] and F(cert["slack"]) >= 0


def test_hit_low_is_a_floor_not_a_ceiling():
    # regression: "hit 1.30 (Low)" once parsed as a ceiling and produced a fake book
    assert parse_range("Will GBP/USD hit 1.30 (Low) in 2026?")[1:] == ("min", None, 1.3)
    assert parse_range("Will GBP/USD hit 1.40 (High) in 2026?")[1:] == ("max", 1.4, None)
    assert parse_range("Will Bitcoin hit $100k in 2026?") is None  # direction unknown: skip


def test_kalshi_variables_split_by_line_and_time():
    from dutchbook.venues.kalshi import variable_key
    ev = "KXNFLRSHYDSPROT-26NOV29ATLMIN"
    a = variable_key(ev, {"ticker": ev + "-MINKCOUSINS8-10", "yes_sub_title": "Kirk Cousins: 10+", "expected_expiration_time": "t"})
    b = variable_key(ev, {"ticker": ev + "-MINKCOUSINS8-15", "yes_sub_title": "Kirk Cousins: 15+", "expected_expiration_time": "t"})
    c = variable_key(ev, {"ticker": ev + "-MINAJONES33-20", "yes_sub_title": "Aaron Jones Sr.: 20+", "expected_expiration_time": "t"})
    d = variable_key("KXUSCLIMATE", {"ticker": "KXUSCLIMATE-2025", "yes_sub_title": "By 2025", "expected_expiration_time": "2025"})
    e = variable_key("KXUSCLIMATE", {"ticker": "KXUSCLIMATE-2030", "yes_sub_title": "By 2030", "expected_expiration_time": "2030"})
    assert a == b and a != c and d != e


def _shares_fee_contract(label, bid, ask, rate, **kw):
    c = C(label, bid, ask, rate=rate, **kw)
    c.fee.maybe_in_shares = True
    return c


def test_fee_taken_in_shares_can_kill_a_cheap_leg_book():
    # ladder inversion: P(>20) bid 0.012 above P(>10) ask 0.005, rate 0.01.
    # As a cash fee this is +0.7% per pair; if the fee comes out of the cheap
    # leg's shares (0.995 of a share lost per 100), the edge is mostly gone.
    cs = [_shares_fee_contract("a10", "0.004", "0.005", "0.01", lo=10, depth=1000),
          _shares_fee_contract("a20", "0.012", "0.013", "0.01", lo=20, depth=1000)]
    worlds, pay = build_numeric(cs, mutex=False, exactly_one=False)
    g = group(cs, worlds, pay, kind="numeric")
    fills = size_book(g)
    if fills:  # whatever the solver buys must survive both fee readings exactly
        chk = check_portfolio(g, fills)
        assert chk.ok
    from dutchbook.solver import Fill
    naive = check_portfolio(g, [Fill(cs[0], "YES", F("0.005"), F(1000)), Fill(cs[1], "NO", F("0.988"), F(1000))])
    assert naive.fee_model == "shares"  # the worse reading is the binding one


def test_min_order_value_in_dollars():
    from dutchbook.solver import Fill
    cs = [C("a", "0.25", "0.30"), C("b", "0.25", "0.30")]
    for c in cs:
        c.min_value = F(5)
    worlds, pay = build_mutex(cs, exhaustive=True)
    g = group(cs, worlds, pay)
    small = check_portfolio(g, [Fill(cs[0], "YES", F("0.30"), F(10)), Fill(cs[1], "YES", F("0.30"), F(10))])
    assert not small.ok and any("below venue minimum $" in p for p in small.problems)
    fills = size_book(g)
    assert check_portfolio(g, fills).ok and all(f.shares * f.price >= 5 for f in fills)


def test_unknown_fee_shape_gives_zero_lower_bound():
    fm = FeeModel(F("0.25"), exponent=F(2))
    assert fm.per_share_lower(F("0.5")) == 0
    assert fm.per_share_upper(F("0.5")) >= F("0.25") * F("0.0625")
