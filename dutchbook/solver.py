"""The two linear programs, one per side of Ville's theorem.

For a group with instruments j (each a buyable leg with all-in unit cost c_j
and payoff vector P_j over worlds w), exactly one of these holds:

  (A) a Dutch book: shares x >= 0 with   sum_j x_j P_j(w)  >  sum_j x_j c_j   for every world w
  (B) a coherent price: a probability q over worlds with   E_q[P_j] <= c_j   for every j

(B) says some probability distribution prices every leg at or below its
cost, so no portfolio can beat its cost in every world. We always produce
one of the two and re-check it exactly in ``verify``.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Optional

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, linprog, milp

from .model import ONE, ZERO, Contract, Group, Level, leg_payoff


@dataclass
class Screen:
    status: str  # "arb" | "coherent"
    margin: float  # cert: min slack (>=0); arb: guaranteed return per $1 of cost
    q: Optional[list[float]] = None
    x: Optional[list[float]] = None
    legs: Optional[list] = None
    costs: Optional[list[Fraction]] = None


def leg_costs(group: Group, *, fees: bool):
    """Top-of-book all-in unit cost for every leg, with the fee lower bound."""
    legs = group.instruments()
    costs = []
    for c, side, _ in legs:
        p = c.yes_ask if side == "YES" else c.no_ask
        costs.append(p + (c.fee.per_share_lower(p) if fees else ZERO))
    return legs, costs


def screen(group: Group, *, fees: bool = True) -> Screen:
    legs, costs = leg_costs(group, fees=fees)
    W = len(group.worlds)
    n = len(legs)
    if n == 0:
        return Screen("coherent", 1.0, q=[1.0 / W] * W, legs=legs, costs=costs)
    P = np.array([leg[2] for leg in legs], dtype=float)  # n x W
    c = np.array([float(v) for v in costs])

    # (B) maximise s  s.t.  P q + s <= c,  sum q = 1,  q >= 0,  s <= 1
    # variables [q_0..q_{W-1}, s]
    obj = np.zeros(W + 1)
    obj[-1] = -1.0
    A_ub = np.hstack([P, np.ones((n, 1))])
    A_eq = np.hstack([np.ones((1, W)), np.zeros((1, 1))])
    res = linprog(
        obj,
        A_ub=A_ub,
        b_ub=c,
        A_eq=A_eq,
        b_eq=[1.0],
        bounds=[(0, None)] * W + [(None, 1.0)],
        method="highs",
    )
    if res.status != 0:
        raise RuntimeError(f"certificate LP failed: {res.message}")
    s = -res.fun
    q = list(res.x[:W])
    if s >= -1e-12:
        return Screen("coherent", s, q=q, legs=legs, costs=costs)

    # (A) maximise t - c.x  s.t.  P^T x >= t,  c.x <= 1,  x >= 0
    obj = np.concatenate([c, [-1.0]])
    A_ub = np.vstack([
        np.hstack([-P.T, np.ones((W, 1))]),
        np.concatenate([c, [0.0]])[None, :],
    ])
    b_ub = np.concatenate([np.zeros(W), [1.0]])
    res2 = linprog(obj, A_ub=A_ub, b_ub=b_ub, bounds=[(0, None)] * n + [(None, None)], method="highs")
    if res2.status != 0:
        raise RuntimeError(f"portfolio LP failed: {res2.message}")
    return Screen("arb", -res2.fun, q=q, x=list(res2.x[:n]), legs=legs, costs=costs)


# ------------------------------------------------------------ sizing (MILP) --


@dataclass
class Fill:
    contract: Contract
    side: str
    price: Fraction
    shares: Fraction


def fee_models(group: Group) -> list[str]:
    """Fee readings every Dutch book must survive (see FeeModel)."""
    if any(c.fee.maybe_in_shares and c.fee.rate > 0 for c in group.contracts):
        return ["cash", "shares"]
    return ["cash"]


def size_book(group: Group, *, max_capital: float = 25_000.0, time_limit: float = 20.0):
    """Largest guaranteed profit buying real resting orders, as a MILP.

    Variables: whole shares bought at each book level, a binary per level
    (charging one fee tick, which upper-bounds rounding), a binary per leg
    (venue minimum order, in shares and in dollars), and g, the guaranteed
    profit. g must sit below the profit in every world under every fee
    reading: fee paid in cash, or fee taken out of the shares received.
    """
    rows = []  # (leg index, contract, side, Level, payoff)
    legs = []
    for c in group.contracts:
        for side, book in (("YES", c.yes_book), ("NO", c.no_book)):
            if not book:
                continue
            li = len(legs)
            pay = leg_payoff(c.payoff, side)
            legs.append((c, side, pay))
            for lv in book:
                if lv.size >= 1 and 0 < lv.price < 1:
                    rows.append((li, c, side, lv, pay))
    if not rows:
        return []
    W = len(group.worlds)
    R, L = len(rows), len(legs)
    nv = 2 * R + L + 1  # x[R] | y[R] | z[L] | g
    obj = np.zeros(nv)
    obj[-1] = -1.0  # maximise g

    A, lb, ub = [], [], []
    for model in fee_models(group):
        for w in range(W):
            r = np.zeros(nv)
            r[-1] = 1.0
            for i, (_, c, _, lv, pay) in enumerate(rows):
                p = lv.price
                f = c.fee.per_share_upper(p)
                tick = float(c.fee.tick) if c.fee.rate > 0 else 0.0
                if model == "shares" and c.fee.maybe_in_shares:
                    kept = float(1 - f / p)
                    r[i] = -(pay[w] * kept - float(p))
                    r[R + i] = pay[w] * tick / float(p)
                else:
                    r[i] = -(pay[w] - float(p + f))
                    r[R + i] = tick
            A.append(r); lb.append(-np.inf); ub.append(0.0)
    for i, (li, _, _, lv, _) in enumerate(rows):
        r = np.zeros(nv); r[i] = 1.0; r[R + i] = -float(int(lv.size))
        A.append(r); lb.append(-np.inf); ub.append(0.0)
        r = np.zeros(nv); r[R + i] = 1.0; r[2 * R + li] = -1.0
        A.append(r); lb.append(-np.inf); ub.append(0.0)
    for li, (c, _, _) in enumerate(legs):
        r_n = np.zeros(nv)
        r_v = np.zeros(nv)
        for i, row in enumerate(rows):
            if row[0] == li:
                r_n[i] = 1.0
                r_v[i] = float(row[3].price)
        r_n[2 * R + li] = -float(c.min_order)
        r_v[2 * R + li] = -float(c.min_value)
        A.append(r_n); lb.append(0.0); ub.append(np.inf)
        A.append(r_v); lb.append(0.0); ub.append(np.inf)
    r = np.zeros(nv)
    for i, (_, c, _, lv, _) in enumerate(rows):
        r[i] = float(lv.price + c.fee.per_share_upper(lv.price))
    A.append(r); lb.append(-np.inf); ub.append(max_capital)

    upper = np.array([float(int(row[3].size)) for row in rows] + [1.0] * (R + L) + [np.inf])
    lower = np.concatenate([np.zeros(nv - 1), [-np.inf]])
    integrality = np.ones(nv); integrality[-1] = 0
    res = milp(
        obj,
        constraints=LinearConstraint(np.array(A), lb, ub),
        bounds=Bounds(lower, upper),
        integrality=integrality,
        options={"time_limit": time_limit, "disp": False},
    )
    if res.x is None or res.x[-1] <= 1e-9:
        return []
    fills = []
    for i, (_, c, side, lv, _) in enumerate(rows):
        k = int(round(res.x[i]))
        if k > 0:
            fills.append(Fill(c, side, lv.price, Fraction(k)))
    return fills
