"""Exact re-checks. The LP solver is a search tool; this file is the judge.

Every claim dutchbook prints is one of:

* a portfolio of real fills whose worst-case payout minus all-in cost
  (prices + fees rounded up to the cent, per fill) is > 0 in every world, or
* a probability vector q (rationals, summing to exactly 1) under which every
  buyable leg costs at least its expected payoff.

Both are checked here with ``fractions.Fraction``; no floats.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .model import ONE, ZERO, Group, leg_payoff


@dataclass
class PortfolioCheck:
    ok: bool
    cost: Fraction
    fees: Fraction
    worst_payout: Fraction
    worst_world: str
    best_payout: Fraction
    profit: Fraction  # guaranteed: worst_payout - cost
    payouts: list[Fraction]
    problems: list[str]
    fee_model: str = "cash"


def check_portfolio(group: Group, fills) -> PortfolioCheck:
    """Exact profit in every world, under every fee reading (worst one kept)."""
    problems = []
    W = len(group.worlds)
    used: dict[tuple[str, str, Fraction], Fraction] = {}
    per_leg: dict[tuple[str, str], list[Fraction]] = {}
    for f in fills:
        if f.shares <= 0 or f.shares.denominator != 1:
            problems.append(f"non-integer or empty fill {f.shares}")
        book = f.contract.yes_book if f.side == "YES" else f.contract.no_book
        avail = sum((lv.size for lv in (book or []) if lv.price == f.price), ZERO)
        k = (f.contract.id, f.side, f.price)
        used[k] = used.get(k, ZERO) + f.shares
        if used[k] > avail:
            problems.append(f"{f.contract.id} {f.side} @{f.price}: {used[k]} > {avail} resting")
        acc = per_leg.setdefault((f.contract.id, f.side), [ZERO, ZERO])
        acc[0] += f.shares
        acc[1] += f.shares * f.price
    by_id = {c.id: c for c in group.contracts}
    for (cid, side), (n, value) in per_leg.items():
        c = by_id.get(cid)
        if c is None:
            problems.append(f"{cid} not in group")
            continue
        if n < c.min_order:
            problems.append(f"{cid} {side}: {n} shares below venue minimum {c.min_order}")
        if value < c.min_value:
            problems.append(f"{cid} {side}: ${value} below venue minimum ${c.min_value}")

    best = None
    in_shares_possible = any(f.contract.fee.maybe_in_shares and f.contract.fee.rate > 0 for f in fills)
    for model in (["cash", "shares"] if in_shares_possible else ["cash"]):
        payouts = [ZERO] * W
        cost = fees = ZERO
        for f in fills:
            fee = f.contract.fee.fill_fee(f.shares, f.price)
            fees += fee
            pay = leg_payoff(f.contract.payoff, f.side)
            if model == "shares" and f.contract.fee.maybe_in_shares:
                got = f.shares - fee / f.price  # fee taken out of the shares
                cost += f.shares * f.price
            else:
                got = f.shares
                cost += f.shares * f.price + fee
            for w in range(W):
                payouts[w] += got * pay[w]
        wi = min(range(W), key=lambda w: payouts[w])
        profit = payouts[wi] - cost
        if best is None or profit < best[0]:
            best = (profit, cost, fees, payouts, wi, model)
    profit, _, fees, payouts, wi, model = best
    cost = sum((f.shares * f.price for f in fills), ZERO) + fees  # what you hand over
    return PortfolioCheck(
        ok=profit > 0 and not problems,
        cost=cost,
        fees=fees,
        worst_payout=payouts[wi],
        worst_world=group.worlds[wi],
        best_payout=max(payouts),
        profit=profit,
        payouts=payouts,
        problems=problems,
        fee_model=model,
    )


def rationalize(q: list[float], denom: int = 10**9) -> list[Fraction]:
    qs = [Fraction(max(v, 0.0)).limit_denominator(denom) for v in q]
    s = sum(qs)
    if s == 0:
        return [Fraction(1, len(q))] * len(q)
    return [v / s for v in qs]


@dataclass
class CertCheck:
    ok: bool
    worst_slack: Fraction  # min over legs of cost - E_q[payoff]
    worst_leg: str


def check_certificate(group: Group, q: list[Fraction], legs, costs) -> CertCheck:
    if any(v < 0 for v in q) or sum(q) != 1 or len(q) != len(group.worlds):
        return CertCheck(False, Fraction(-1), "q is not a probability vector")
    worst, wl = None, ""
    for (c, side, pay), cost in zip(legs, costs):
        ev = sum((qw * a for qw, a in zip(q, pay)), ZERO)
        slack = cost - ev
        if worst is None or slack < worst:
            worst, wl = slack, f"{c.label} {side}"
    if worst is None:
        worst = ONE
    return CertCheck(worst >= 0, worst, wl)
