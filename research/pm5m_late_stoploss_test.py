"""Question (2026-12-01): the late-favourite rule buys the 60-80c favourite with 120-90 s left and holds.
Would a stop loss (sell when the side's bid falls to X) lose less than holding to the result?

Entry: first second between 120 and 90 s before the close where a side's ask is 60-80c; buy $10 at that ask.
Stop:  every second after entry, if that side's best bid <= X, sell all shares at that bid (taker fee
       0.05*p*(1-p) per share on both buy and sell). Otherwise hold to the official result.
Data:  real_data/market_rec recorded order books (BTC 5-minute rounds). Day .db files as arguments.
Note:  assumes the whole $10 sells at the best bid (no thinner book), so real stops would be a bit worse.
"""
import bisect
import collections
import sqlite3
import sys
from datetime import datetime, timezone

RATE = 0.05
R = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
rounds = {r: res for r, res in R.execute(
    "select round_ts, result from rounds where coin='btc' and tf='5m' and result in ('UP','DOWN')")}
toks = {(r, s): t for t, r, s in R.execute("select tok, round_ts, side from tokens where coin='btc' and tf='5m'")}
want = set(toks.values())

Q = collections.defaultdict(list)
for f in sys.argv[1:]:
    D = sqlite3.connect(f"file:{f}?mode=ro&immutable=1", uri=True)
    for tok, ts, bid, ask in D.execute("select tok, ts_recv, bid, ask from quotes"):
        if tok in want:
            Q[tok].append((ts, bid, ask))
for v in Q.values():
    v.sort()
QT = {k: [x[0] for x in v] for k, v in Q.items()}


def quote(r, side, t, max_age=10):
    tok = toks.get((r, side))
    if tok not in Q:
        return None
    i = bisect.bisect_right(QT[tok], t) - 1
    if i < 0 or t - QT[tok][i] > max_age:
        return None
    return Q[tok][i]


def fee(n, p):
    return RATE * p * (1 - p) * n


# collect entries + the bid path after entry
trades = []
for r, res in sorted(rounds.items()):
    entry = None
    for t in range(r + 180, r + 211):
        for side in ("UP", "DOWN"):
            q = quote(r, side, t)
            if q and q[2] and 0.60 <= q[2] <= 0.80:
                entry = (t, side, q[2]); break
        if entry:
            break
    if not entry:
        continue
    t0, side, px = entry
    path = []
    for t in range(t0 + 1, r + 300):
        q = quote(r, side, t)
        if q and q[1] is not None:
            path.append((t, q[1]))
    trades.append((r, side, px, side == res, path))

print(f"{len(trades)} trades on {len(set(int(x[0] // 86400) for x in trades))} days")


def run(stop, min_left=0):
    tot, w, stopped, stopped_winners, rows = 0.0, 0, 0, 0, []
    for r, side, px, won, path in trades:
        n = 10 / px
        cost = 10 + fee(n, px)
        out = None
        if stop is not None:
            for t, bid in path:
                if bid <= stop and r + 300 - t >= min_left:
                    out = n * bid - fee(n, bid); stopped += 1; stopped_winners += won
                    break
        if out is None:
            out = n if won else 0.0
            w += won
        pnl = out - cost
        tot += pnl
        rows.append((r, pnl))
    days = collections.defaultdict(float)
    for r, p in rows:
        days[datetime.fromtimestamp(r, timezone.utc).strftime("%m-%d")] += p
    return tot, stopped, stopped_winners, days


base = None
for stop in (None, 0.55, 0.50, 0.45, 0.40, 0.35, 0.30, 0.25, 0.20, 0.15, 0.10):
    tot, st, sw, days = run(stop)
    base = tot if stop is None else base
    name = "hold (no stop)" if stop is None else f"stop at {stop * 100:.0f}c"
    print(f"{name:15s} P&L {tot:+8.2f}  per trade {tot / len(trades):+.2f}  stopped {st:3d} "
          f"(of them would have WON {sw:3d})  days " + " ".join(f"{d}:{v:+.0f}" for d, v in sorted(days.items())))

# how deep do winners dip, how do losers fall?
wins = [min([b for _, b in p] or [1]) for _, _, _, won, p in trades if won]
loss = [p for _, _, _, won, p in trades if not won]
print(f"\nwinners: {len(wins)}; dipped to <=50c: {sum(m <= .5 for m in wins)}, <=40c: {sum(m <= .4 for m in wins)}, "
      f"<=30c: {sum(m <= .3 for m in wins)}, <=20c: {sum(m <= .2 for m in wins)}")
print(f"losers: {len(loss)}; ever bid >=50c after entry? the first bid seen at/below 50c, 30c (gap check):")
gaps50, gaps30 = [], []
for p in loss:
    b50 = next((b for _, b in p if b <= .5), None)
    b30 = next((b for _, b in p if b <= .3), None)
    if b50 is not None: gaps50.append(b50)
    if b30 is not None: gaps30.append(b30)
if gaps50:
    print(f"  stop 50c: fills avg {sum(gaps50) / len(gaps50) * 100:.0f}c (worst {min(gaps50) * 100:.0f}c) on {len(gaps50)} losers")
if gaps30:
    print(f"  stop 30c: fills avg {sum(gaps30) / len(gaps30) * 100:.0f}c (worst {min(gaps30) * 100:.0f}c) on {len(gaps30)} losers")
wr = sum(x[3] for x in trades) / len(trades)
ap = sum(x[2] for x in trades) / len(trades)
print(f"\nhold: won {wr:.0%} at avg price {ap * 100:.1f}c")

# is the stop "fair"? compare the average fill price with how often stopped trades went on to win
print("\nstop level: avg sell price vs share of stopped trades that would have won (sell is good if price > win share)")
for stop in (0.50, 0.40, 0.30, 0.25, 0.20, 0.15):
    fills, wons, left = [], [], []
    for r, side, px, won, path in trades:
        for t, bid in path:
            if bid <= stop:
                fills.append(bid); wons.append(won); left.append(r + 300 - t); break
    print(f"  {stop * 100:.0f}c: {len(fills)} stops, avg sell {sum(fills) / len(fills) * 100:.0f}c, "
          f"won anyway {sum(wons) / len(wons):.0%}, avg {sum(left) / len(left):.0f} s left")
for half, hrs in (("00-12 UTC", range(0, 12)), ("12-24 UTC", range(12, 24))):
    sub = [x for x in trades if datetime.fromtimestamp(x[0], timezone.utc).hour in hrs]
    keep = trades
    trades = sub
    print(f"{half}: {len(sub)} trades  hold {run(None)[0]:+.2f}  stop30 {run(0.30)[0]:+.2f}  stop25 {run(0.25)[0]:+.2f}  "
          f"stop20 {run(0.20)[0]:+.2f}  stop15 {run(0.15)[0]:+.2f}")
    trades = keep
