"""Core data model.

Everything that touches money is a ``Fraction``. Floats only appear inside the
LP solver, and nothing the solver says is trusted until ``verify`` re-checks it
in exact rational arithmetic.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Optional

ZERO = Fraction(0)
ONE = Fraction(1)
CENT = Fraction(1, 100)


def frac(x) -> Fraction:
    """Exact Fraction from an API value ("0.0400", 0.23, "346.25", 5)."""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, float):
        # API floats are short decimals; go through repr to stay exact.
        return Fraction(repr(x))
    return Fraction(str(x).strip())


@dataclass(frozen=True)
class Level:
    """One resting order level you can lift: buy ``size`` shares at ``price``."""

    price: Fraction
    size: Fraction


@dataclass
class FeeModel:
    """Taker fee per fill, shaped ``rate * shares * (p * (1 - p)) ** exponent``.

    Kalshi: 0.07 x the series multiplier, exponent 1, charged in cash and
    rounded up to the cent. Polymarket: the market's ``feeSchedule``. Its docs
    say the fee is calculated in USDC, but its exchange contract collects a
    buyer's fee out of the shares received, so ``maybe_in_shares`` makes every
    claim hold under both readings.

    ``per_share_lower`` is a lower bound on the true fee (used for
    certificates); ``fill_fee`` is an upper bound on what one fill can cost
    (used for Dutch books): the larger of the two shape readings, rounded up.
    """

    rate: Fraction
    tick: Fraction = CENT
    exponent: Fraction = ONE
    maybe_in_shares: bool = False

    def _base(self, p: Fraction) -> Fraction:
        return p * (ONE - p)

    def per_share_lower(self, p: Fraction) -> Fraction:
        if self.exponent != 1:
            return ZERO  # shape not documented: only zero is a safe lower bound
        return self.rate * self._base(p)

    def per_share_upper(self, p: Fraction) -> Fraction:
        b = self._base(p)
        if self.exponent == 1 or b == 0:
            return self.rate * b
        other = Fraction(math.ceil(float(b) ** float(self.exponent) * 1e12), 10**12)
        return self.rate * max(b, other)

    def fill_fee(self, shares: Fraction, p: Fraction) -> Fraction:
        raw = shares * self.per_share_upper(p)
        if raw == 0:
            return ZERO
        n = -(-raw // self.tick)  # ceil
        return n * self.tick


@dataclass
class Contract:
    """A binary contract. ``payoff[w]`` is 1 if YES pays in world ``w``, 0 if NO
    pays, and -1 if the rules don't settle it (then neither leg is counted as
    paying there, which is the pessimistic reading for a buyer of either)."""

    venue: str
    id: str
    label: str
    question: str
    url: str
    fee: FeeModel
    yes_bid: Optional[Fraction] = None
    yes_ask: Optional[Fraction] = None
    no_ask: Optional[Fraction] = None  # = 1 - yes_bid on both venues
    yes_ask_size: Optional[Fraction] = None
    no_ask_size: Optional[Fraction] = None
    # depth (filled in only for groups that need sizing)
    yes_book: Optional[list[Level]] = None
    no_book: Optional[list[Level]] = None
    # filled by the structure builder
    payoff: list[int] = field(default_factory=list)
    # numeric / date structure, used by the builders and the charts
    lo: Optional[float] = None
    hi: Optional[float] = None
    deadline: Optional[str] = None
    min_order: Fraction = ONE  # shares per leg
    min_value: Fraction = ZERO  # dollars per leg
    book_token: Optional[str] = None  # Polymarket YES token id / Kalshi ticker

    @property
    def mid(self) -> Optional[Fraction]:
        if self.yes_bid is not None and self.yes_ask is not None:
            return (self.yes_bid + self.yes_ask) / 2
        return None


@dataclass
class Group:
    """Contracts whose payoffs are all functions of one unknown world."""

    venue: str
    key: str
    title: str
    kind: str  # "mutex" | "numeric" | "date"
    url: str
    worlds: list[str]
    contracts: list[Contract]
    end_date: Optional[str] = None
    category: str = ""
    volume24h: float = 0.0
    volume: float = 0.0
    notes: list[str] = field(default_factory=list)
    exhaustive_assumed: bool = False  # True only for the labelled "if-complete" variant

    def instruments(self):
        """Every buyable leg: (contract, side, payoff vector over worlds)."""
        out = []
        for c in self.contracts:
            if c.yes_ask is not None and c.yes_ask < 1:
                out.append((c, "YES", leg_payoff(c.payoff, "YES")))
            if c.no_ask is not None and c.no_ask < 1:
                out.append((c, "NO", leg_payoff(c.payoff, "NO")))
        return out


def leg_payoff(payoff: list[int], side: str) -> list[int]:
    want = 1 if side == "YES" else 0
    return [int(a == want) for a in payoff]
