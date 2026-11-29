"""
Does a stop-loss help the user's Polymarket rule? PRE-REGISTERED 2026-11-26 before running.
Rule: previous round's winner, bought 30 s in at 35-65c (+1c), $1, cash out at +40%. Compared exits:
hold to the close (current), stop when the side can only be sold for -30% (and -50%), with fees.
Data A: Polymarket minute prices (~41 days). Data B: recorder's real bid/ask since 2026-11-23.
"""
import bisect
import json
import sqlite3

import numpy as np

from research import pm15m as pm

FEE, SPREAD, LO, HI, TP = 0.07, 0.01, 0.35, 0.65, 0.40


def fee(p, n):
    return n * FEE * p * (1 - p)


def trade(px_in, path, won, stop):
    n = 1.0 / px_in
    cost = 1.0 + fee(px_in, n)
    for sp in path:
        val = n * sp - fee(sp, n)
        if val - cost >= TP:
            return val - cost, "tp"
        if stop is not None and val - cost <= -stop:
            return val - cost, "stop"
    return n * (1.0 if won else 0.0) - cost, "close"


def data_a():
    pm.use_timeframe("5m")
    rounds = {}
    for ln in open(pm.ROUNDS):
        try:
            r = json.loads(ln)
        except Exception:
            continue
        if not r.get("missing") and len(r.get("up", [])) >= 3:
            rounds[r["start"]] = r
    for s in sorted(rounds):
        prev = rounds.get(s - 300)
        if not prev:
            continue
        side, r = prev["winner"], rounds[s]
        p = pm.price_at(r["up"], s + 30)
        if p is None:
            continue
        px = (p if side == "Up" else 1 - p) + SPREAD
        if LO <= px <= HI:
            yield px, [((q if side == "Up" else 1 - q) - SPREAD) for t, q in r["up"] if s + 30 < t < s + 300], side == r["winner"]


def data_b():
    db = sqlite3.connect("file:polymarket_sentinel/round_recorder.db?mode=ro", uri=True)
    def series(src):
        rows = db.execute("select ts, value from ticks where coin='BTC' and source=? order by ts", (src,)).fetchall()
        return [r[0] for r in rows], [r[1] for r in rows]
    at, av = series("pm_up_ask")
    bt, bv = series("pm_up_bid")
    rs = {r: json.loads(s).get("outcome_official") for r, s in db.execute("select round_ts, summary_json from rounds where coin='BTC'")}
    rs = {r: o for r, o in rs.items() if o in ("UP", "DOWN")}
    for r in sorted(rs):
        if r < at[0] + 60 or (r - 300) not in rs:
            continue
        side = rs[r - 300]
        i = bisect.bisect_left(at, r + 30)
        if i >= len(at) or at[i] > r + 60:
            continue
        j = bisect.bisect_right(bt, at[i]) - 1
        if j < 0:
            continue
        px = av[i] if side == "UP" else 1 - bv[j]
        if not LO <= px <= HI:
            continue
        path = []
        for k in range(bisect.bisect_right(bt, at[i]), bisect.bisect_left(bt, r + 300)):
            m = bisect.bisect_right(at, bt[k]) - 1
            path.append(bv[k] if side == "UP" else 1 - av[m])
        yield px, path, side == rs[r]


if __name__ == "__main__":
    for name, src in (("A) minute prices, ~41 days", data_a), ("B) real bid/ask since Nov 23", data_b)):
        rows = list(src())
        print(name, f"({len(rows)} trades)")
        for label, stop in (("hold to close", None), ("stop at -30%", 0.30), ("stop at -50%", 0.50)):
            res = [trade(px, path, won, stop) for px, path, won in rows]
            v = np.array([x[0] for x in res])
            kinds = {k: sum(1 for x in res if x[1] == k) for k in ("tp", "stop", "close")}
            losers = v[v < 0]
            print(f"  {label:14s} total {v.sum():+8.2f}$  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  "
                  f"avg loss {losers.mean() if len(losers) else 0:+.2f}  exits {kinds}")
