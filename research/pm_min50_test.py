"""
PRE-REGISTERED 2026-11-26 ~08:10 UTC, before running: does a 50c minimum help the user's trend rule?
Rule (as running): buy the previous round's winner, $1, cash out at +40% (after fees), in the last 60 s sell
if worth under 30c, else hold to the result. Compared: entry price 35-85c (now) vs 50-85c.
Data A: recorder's real best bid/ask (every ~2 s, since 2026-11-23), entry 10 s into the round.
Data B: Polymarket minute prices (~41 days, research/pm15m.py cache), entry 30 s in (minute data is too
coarse for 10 s); exits use the minute prices.
Costs: 1c spread on B (A uses the real bid/ask), taker fee 0.07*p*(1-p) per share on buys and sells.
"""
import bisect
import json
import sqlite3

import numpy as np

from research import pm15m as pm

FEE = 0.07


def fee(p, n):
    return n * FEE * p * (1 - p)


def trade(px, path, won):
    """path = [(seconds_left, sell_price)]"""
    n = 1.0 / px
    cost = 1.0 + fee(px, n)
    for rem, sp in path:
        val = n * sp - fee(sp, n)
        if val - cost >= 0.40:
            return val - cost
        if rem <= 60 and 0 < sp < 0.30:
            return val - cost
    return n * (1.0 if won else 0.0) - cost


def data_a():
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
        i = bisect.bisect_left(at, r + 10)
        if i >= len(at) or at[i] > r + 20:
            continue
        j = bisect.bisect_right(bt, at[i]) - 1
        if j < 0:
            continue
        px = av[i] if side == "UP" else 1 - bv[j]
        path = []
        for k in range(bisect.bisect_right(bt, at[i]), bisect.bisect_left(bt, r + 300)):
            m = bisect.bisect_right(at, bt[k]) - 1
            path.append((r + 300 - bt[k], bv[k] if side == "UP" else 1 - av[m]))
        yield r, px, path, side == rs[r]


def data_b():
    pm.use_timeframe("5m")
    rounds = {}
    for ln in open(pm.ROUNDS):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and len(x.get("up", [])) >= 3:
            rounds[x["start"]] = x
    for s in sorted(rounds):
        prev = rounds.get(s - 300)
        if not prev:
            continue
        side, x = prev["winner"], rounds[s]
        p = pm.price_at(x["up"], s + 30)
        if p is None:
            continue
        px = (p if side == "Up" else 1 - p) + 0.01
        path = [(s + 300 - t, (q if side == "Up" else 1 - q) - 0.01) for t, q in x["up"] if s + 30 < t < s + 300]
        yield s, px, path, side == x["winner"]


def report(name, rows):
    print(name)
    for lo in (0.35, 0.50):
        res = [(r, trade(px, path, won)) for r, px, path, won in rows if lo <= px <= 0.85]
        v = np.array([x[1] for x in res])
        h = len(v) // 2
        w, l = v[v > 0], v[v <= 0]
        print(f"  {lo * 100:.0f}-85c: {len(v):5d} trades  total {v.sum():+8.2f}$  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  "
              f"avg win {w.mean():+.2f}  avg loss {l.mean():+.2f}  halves {v[:h].mean():+.4f} / {v[h:].mean():+.4f}")


if __name__ == "__main__":
    report("A) real bid/ask, entry at 10 s (since Nov 23)", list(data_a()))
    report("B) minute prices, entry at 30 s (~41 days)", list(data_b()))
