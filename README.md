# dutchbook

Finds bets on Polymarket and Kalshi that pay off however things turn out, sized against the real order book and after fees. When a group of bets has none, it writes down an exact proof of that instead.

**Live page:** https://thewingthewong.github.io/dutchbook/ (rescanned every 6 hours)

![payout wall](docs/wall.png)

## What it found on 27 Nov 2026, 07:55 UTC

| | |
|---|---|
| Open events read | 38,557 (Polymarket 17,098, Kalshi 21,459) |
| Live Polymarket order books read | 63,575 |
| Groups of contracts tied to one outcome | 25,228 |
| Groups with an exact no-arbitrage certificate | 25,212 |
| Groups that contradict themselves before fees | 60 |
| Contradictions still open after fees, on the top of the book | 16 |
| Dutch books that survive real depth, fees (read both ways) and minimum orders | **2** |
| Guaranteed profit across those 2 | $20.06 on $3,126.94 of capital |

The bigger one is Polymarket's "Base FDV above ___ one day after launch?" ladder. "Above $10B" was bid at 15¢ while "above $8B" was offered at 14¢, even though $10B can't happen without $8B also happening. dutchbook buys 3,015 YES on $8B at 14¢ and 2,996 NO on $10B at 85¢, for $2,976.16 including fees. That locks in **$19.84** in every outcome, under either reading of how Polymarket takes its fee. The extra 19 YES shares are there because one reading takes the fee out of the shares you receive. The money is tied up until 2028, so that works out to about 0.6% a year.

Mostly, these markets agree with themselves. Out of 25,228 groups, the contradictions that survive real trading costs add up to $20. Of the 60 pre-fee contradictions, fees closed 44. Of the 16 that remained, 14 couldn't be filled in whole shares above the venue's minimum order (Polymarket's minimum is in dollars, which rules out buying 50 shares at 0.2¢). Both survivors sit on long-dated, thin ladders and pay less than a savings account.

The bigger numbers sit somewhere else. On 144 events, buying one share of every listed outcome costs less than $1. That's free money only if the list is complete, and neither venue promises that. So dutchbook reports the gap as a price instead: the market's minimum odds on "something not on this list". On the AFC Asian Cup 2027 group-winner markets, buying one of each team costs about 25¢. If each list really is the whole group, that's a large arbitrage. dutchbook can't prove it is, so it doesn't count them.

## How it works

**1. Worlds.** Contracts that hang off the same event get one shared list of possible resolutions:

- *Brackets and thresholds* ("BTC between $60k and $62k", "above $90,000", "dips below 4.6%") become intervals on one number line.
- *Deadlines* ("by March", "by June") become windows in time. Hitting a target by March means it was also hit by June.
- *Candidate lists* (mutually exclusive outcomes) get an extra "none of the listed" world, unless the venue lists an "Other" outcome or the brackets tile the whole number line.
- *FOMC decisions* on Kalshi and Polymarket are merged into one world space (cut 50+, cut 25, hold, hike 25, hike 50+, off-grid). A hedge can then use legs from both venues.

Where a rule's wording is ambiguous, every reading becomes its own world. Does "above $90,000" include exactly $90,000? Both answers get a world, and a Dutch book has to win under every one. Two Kalshi markets only share a number line if they share the ticker's variable, the subtitle template, and the same expiration and close times. That rule exists because the first version was fooled (see below).

**2. Two linear programs.** For a group with buyable legs *j*, all-in unit cost *cⱼ*, and payoff matrix *P* over worlds, Ville's theorem says exactly one of these holds:

```
(A)  ∃ x ≥ 0 :  P x  >  (c·x) 1          a portfolio that beats its cost in every world
(B)  ∃ q ∈ Δ :  Pᵀ q ≤  c                a probability on worlds that prices every leg at or below its cost
```

dutchbook solves both with HiGHS (through SciPy). (B) is the certificate. If some single probability distribution makes every leg cost at least its expected payoff, then no portfolio can win in every world.

**3. Sizing.** Every top-of-book contradiction goes to the live order book. It's then solved as a mixed-integer program: whole shares at each resting price level, a binary per level that charges an extra cent to cover fee rounding, a binary per leg for the venue's minimum order, and a $25k capital cap. The objective is the worst-case payout minus the total cost.

**4. Exact checks.** The solver's output is never taken on trust. Each portfolio is re-priced in `fractions.Fraction`: every fill against the depth that was really resting, fees per fill rounded *up* to the cent, the payout in every world. Each certificate is rationalised to a probability vector that sums to exactly 1 and re-checked leg by leg. Everything fetched is saved as a snapshot (attached to the GitHub release, 40 MB), so anyone can re-run the check offline:

```
$ dutchbook verify site/results.json.gz snapshot-20261127T075502.json.gz
...
40641 claims re-verified exactly (2 Dutch books, 144 if-complete books, 40495 certificates), 0 failed
```

CI runs the same command on every push.

**Fees.** Polymarket charges `shares × rate × p × (1 − p)`, with the rate taken from each market's `feeSchedule`. Its docs say the fee is calculated in USDC, but its exchange contract takes a buyer's fee out of the shares received. So every Polymarket Dutch book has to profit under both readings, and the worse one is reported. Kalshi charges `ceil(0.07 × multiplier × contracts × p × (1 − p))` to the cent, with the multiplier taken from each series. Certificates use the unrounded cash fee, which is a lower bound under either reading: taking the fee in shares always costs a buyer more per dollar of payout. Fee schedules with an undocumented exponent get a lower bound of zero.

## Things it got wrong on the way, and the guard that now stops each one

- **"Hit 1.30 (Low)" read as a ceiling.** Polymarket's GBP/USD ladder puts highs and lows in one event. The first parser read "hit 1.30 (Low)" as "reaches at least 1.30", which produced a fake 10% Dutch book. Now "hit" needs an explicit direction ("(High)/(Low)", ↑/↓, "dip to", "reach"). Without one the event is skipped.
- **Kalshi packs many number lines into one event.** "Atlanta vs Minnesota: Rushing Yards" holds every player's ladder at once. Treated as one variable, it showed fake 300% arbitrage. Now groups split on the ticker's variable segment and the subtitle template.
- **Same ticker shape, different measurement.** "US meets its climate goals?" has a 2025 threshold and a 2030 threshold on two different quantities. Now expiration and close times are part of the variable key.

An independent review of the finished code then found four more problems, each fixed before the numbers above were produced:

- **Fees taken in shares.** An earlier scan booked every Polymarket fee as cash and reported 8 Dutch books. With the fee taken out of the shares instead, 7 of those 8 lose money in their worst outcome.
- **Minimum order size is in dollars, not shares.**
- **Certificates read Polymarket's cached quotes.** They now read the live order book, all 63,575 of them, every scan.
- **One unreadable market hidden in an event let the rest look complete.** Unreadable markets now count as outcomes that can still happen.

Each one has a regression test in `tests/`.

## Run it

```
pip install git+https://github.com/TheWingTheWong/dutchbook
dutchbook scan                 # fetch both venues and every Polymarket book (~7 min), solve, verify, write site/ and snapshots/
dutchbook scan --snapshot S    # replay a saved snapshot offline
dutchbook verify site/results.json.gz snapshots/S.json.gz
```

There are no API keys, and the only dependencies are NumPy and SciPy. `scan --venues polymarket` limits the scan to one venue.

## Layout

```
dutchbook/
  structure.py      worlds: number lines, deadlines, candidate lists, ambiguity
  venues/           Polymarket (Gamma + CLOB) and Kalshi (trade API v2) fetch + normalise
  crossvenue.py     FOMC decision buckets linked across both venues
  solver.py         certificate LP, portfolio LP, order-book MILP
  verify.py         exact Fraction checks for both kinds of claim
  scan.py           pipeline, snapshots, incoherence + market-implied distributions
  report.py         the static page (templates/index.html)
tests/              structure, solver, fees, verifier, and the three regressions above
```

## What "guaranteed" means here

The guarantee comes from the contracts' payoffs at the quoted prices. It assumes the orders fill as quoted and that each venue resolves by its own rules. It does not cover settlement disputes, the venue itself failing, or a quote vanishing before you act. It also ignores the time value of locked-up money, which is why the page shows a per-year figure. Kalshi fees are rounded once per price level; if Kalshi rounds per resting order, a fill can cost up to a cent more per extra order. Certificates are exact for dutchbook's model of the outcomes, and that model is cautious: it keeps "someone not listed" and every reading of an ambiguous rule. So a certificate rules out the Dutch books dutchbook could prove, not every edge a trader might find. Kalshi quotes come from its market listing, and the books on the two venues are read a few minutes apart. `dutchbook verify` re-checks prices, fees, depth and payoffs exactly, but it rebuilds the outcome model with the same code. Nothing here is investment advice, and some venues restrict who may trade.

MIT licence.
