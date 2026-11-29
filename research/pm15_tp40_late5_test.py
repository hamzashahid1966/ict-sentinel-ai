"""User's idea 2026-11-29 for the 15-minute bot: sell everything at +40%; and with 5 minutes left, if the
trade is going the wrong way, sell to save something. Compared with holding to the result.
Data: Polymarket 15-minute BTC rounds, minute prices (research/pm15m.py cache). Entry at 30 s, previous
winner at 50-85c, +1c spread on buys, sales at price - 1c, taker fee 0.05*p*(1-p) per share (real rate)."""
import collections, datetime as dt, json
import numpy as np
from research import pm15m as pm

STEP, RATE = 900, 0.05
fee = lambda p, n: n * RATE * p * (1 - p)


def rounds():
    out = {}
    for ln in open(pm.ROUNDS):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and len(x.get("up", [])) >= 3:
            out[x["start"]] = x
    return out


def trade(s, x, side, px, tp, late_px):
    n = 10 / px
    cost = 10 + fee(px, n)
    for t, q in x["up"]:
        if not (s + 30 < t < s + STEP):
            continue
        sp = (q if side == "Up" else 1 - q) - 0.01
        if sp <= 0:
            continue
        val = n * sp - fee(sp, n)
        if tp is not None and val - cost >= tp * 10:
            return val - cost
        if late_px is not None and s + STEP - t <= 300 and sp < late_px:
            return val - cost
    return (n if side == x["winner"] else 0.0) - cost


R = rounds()
rows = []
for s in sorted(R):
    prev = R.get(s - STEP)
    if not prev:
        continue
    p = pm.price_at(R[s]["up"], s + 30)
    if p is None:
        continue
    side = prev["winner"]
    px = (p if side == "Up" else 1 - p) + 0.01
    if 0.50 <= px <= 0.85:
        rows.append((s, R[s], side, px))
days = {dt.datetime.utcfromtimestamp(s).date() for s, *_ in rows}
print(f"{len(rows)} trades over {len(days)} days, $10 each")
for label, tp, lp in (("hold to the result (now)", None, None), ("sell all at +40%", 0.40, None),
                      ("last 5 min: sell if under 50c", None, 0.50), ("last 5 min: sell if under 40c", None, 0.40),
                      ("last 5 min: sell if under 30c", None, 0.30), ("+40% AND last 5 min under 50c", 0.40, 0.50),
                      ("+40% AND last 5 min under 40c", 0.40, 0.40), ("+40% AND last 5 min under 30c", 0.40, 0.30)):
    v = np.array([trade(s, x, side, px, tp, lp) for s, x, side, px in rows])
    byday = collections.defaultdict(float)
    for (s, *_), r in zip(rows, v):
        byday[dt.datetime.utcfromtimestamp(s).date()] += r
    print(f"  {label:32s} per trade {v.mean():+.2f}  total {v.sum():+8.1f}  won {np.mean(v > 0):4.0%}  "
          f"avg win {v[v > 0].mean():+.2f}  avg loss {v[v <= 0].mean():+.2f}  green days {sum(d > 0 for d in byday.values())}/{len(byday)}")
