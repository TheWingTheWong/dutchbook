"""dutchbook command line.

  dutchbook scan               fetch both venues live, write snapshot + results + site
  dutchbook scan --snapshot S  re-run everything offline from a saved snapshot
  dutchbook verify RESULTS SNAPSHOT  re-check every claim in a results file, exactly
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from fractions import Fraction
from pathlib import Path

from . import scan
from .forecast import forecasts
from .report import write_site


def _scan(args):
    snap = scan.load_snapshot(Path(args.snapshot)) if args.snapshot else None
    venues = tuple(args.venues.split(","))
    snap, meta, results = scan.run(snap, venues=venues, log=lambda m: print(m, file=sys.stderr))
    stamp = meta["taken_at"].replace(":", "").replace("-", "")[:15]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if not args.snapshot:
        sp = Path(args.snapshots) / f"snapshot-{stamp}.json.gz"
        scan.save_snapshot(sp, snap)
        meta["snapshot"] = sp.name
        print(f"snapshot  {sp}", file=sys.stderr)
    else:
        meta["snapshot"] = Path(args.snapshot).name
    fc = forecasts(results)
    pub = scan.to_public(meta, results, fc)
    with gzip.open(out / "results.json.gz", "wt", encoding="utf-8") as f:
        json.dump(pub, f, separators=(",", ":"))
    write_site(out, scan.page_data(pub))
    summarize(pub)


def summarize(pub):
    gs = pub["groups"]
    strict = [g for g in gs if not g["conditional"]]
    books = [g for g in strict if g.get("sized", {}).get("ok")]
    cond = [g for g in gs if g["conditional"] and g.get("sized", {}).get("ok")]
    certs = [g for g in strict if g.get("certificate", {}).get("ok")]
    print(f"\n{len(strict)} groups of linked contracts on {', '.join(pub['meta']['venues'])}")
    print(f"  {len(certs)} proven coherent (exact certificate)")
    print(f"  {len(books)} Dutch book{'s' if len(books) != 1 else ''} that survive real order books, fees and minimums")
    for g in sorted(books, key=lambda g: -g["sized"]["profit_f"]):
        s = g["sized"]
        apr = f"{s['apr']*100:.0f}%/yr" if s.get("apr") else "n/a"
        print(f"    ${s['profit_f']:>9.2f} on ${s['cost_f']:>9.2f}  ({apr:>9})  {g['venue']:<10} {g['title'][:60]}")
    if cond:
        print(f"  {len(cond)} more if the listed outcomes are complete")


def _verify(args):
    p = Path(args.results)
    pub = json.loads(gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_text())
    snap = scan.load_snapshot(Path(args.snapshot))
    from .verify import check_certificate, check_portfolio
    from .solver import Fill, leg_costs

    groups = {g.key: g for g in scan.all_groups(snap, pub["meta"]["venues"])}
    n_ok = n_bad = 0
    kinds = {"book": 0, "cond": 0, "cert": 0}
    for r in pub["groups"]:
        g = groups.get(r["key"])
        if g is None:
            print(f"MISSING {r['key']}")
            n_bad += 1
            continue
        scan.attach(g, snap)
        if r.get("sized", {}).get("ok"):
            by = {c.id: c for c in g.contracts}
            fills = [Fill(by[f["contract"]], f["side"], Fraction(f["price"]), Fraction(f["shares"])) for f in r["sized"]["fills"]]
            chk = check_portfolio(g, fills)
            good = chk.ok and str(chk.profit) == r["sized"]["profit"]
            kind = "if-complete book" if r["conditional"] else "dutch book"
            print(f"{'OK ' if good else 'BAD'} {kind:<16} profit {chk.profit} ({float(chk.profit):.2f}, worst fee reading: {chk.fee_model})  {r['title'][:50]}")
        elif r.get("certificate", {}).get("ok"):
            scan.attach(g, snap)
            legs, costs = leg_costs(g, fees=True)
            q = [Fraction(v) for v in r["certificate"]["q"]]
            cc = check_certificate(g, q, legs, costs)
            good = cc.ok
            if not good:
                print(f"BAD certificate  slack {float(cc.worst_slack):.6f} at {cc.worst_leg}  {r['key']}  {r['title'][:50]}")
        else:
            continue
        if good:
            kinds["cert" if not r.get("sized", {}).get("ok") else ("cond" if r["conditional"] else "book")] += 1
        n_ok += good
        n_bad += not good
    print(f"\n{n_ok} claims re-verified exactly ({kinds['book']} Dutch book{'s' if kinds['book'] != 1 else ''}, {kinds['cond']} if-complete books, "
          f"{kinds['cert']} certificates), {n_bad} failed")
    print("This re-checks prices, fees, depth and payoffs against the snapshot. The world model itself is rebuilt by the same code.")
    sys.exit(1 if n_bad else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dutchbook", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="scan venues and write results + site")
    s.add_argument("--snapshot", help="replay a saved snapshot instead of fetching")
    s.add_argument("--venues", default="polymarket,kalshi")
    s.add_argument("--out", default="site")
    s.add_argument("--snapshots", default="snapshots")
    s.set_defaults(fn=_scan)
    v = sub.add_parser("verify", help="re-check every claim in results.json against its snapshot")
    v.add_argument("results")
    v.add_argument("snapshot")
    v.set_defaults(fn=_verify)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
