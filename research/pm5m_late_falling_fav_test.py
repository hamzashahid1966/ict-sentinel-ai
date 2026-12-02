"""Question (2026-12-02): the late-favourite rule lost two rounds on Dec 2 (10:00 and 10:20 UTC). In the first,
the favourite's price had been falling fast (85c -> 71c) in the 30 s before the buy. Would skipping rounds where
the favourite is falling at entry ("falling knife") improve the rule?

Entry: first second between 120 and 90 s before the close where a side's ask is 60-80c; buy $10 at that ask,
       taker fee 0.05*p*(1-p) per share, hold to the official result (as research/pm5m_late_stoploss_test.py).
Signal: change of the favourite's mid price over the W seconds before entry (negative = falling).
Rule:  skip if that change <= -X. Tested for several W and X, by day and on two halves of the data.
Data:  real_data/market_rec recorded order books (BTC 5-minute rounds). Day .db files as arguments.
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
    uri = f"file:{f}?mode=ro" + ("" if f.startswith("real_data") else "&immutable=1")
    D = sqlite3.connect(uri, uri=True)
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


def mid(r, side, t):
    q = quote(r, side, t)
    if not q or q[1] is None or q[2] is None:
        return None
    return (q[1] + q[2]) / 2


def fee(n, p):
    return RATE * p * (1 - p) * n


WINDOWS = (10, 20, 30, 45, 60)
trades = []                                       # (round, side, price, won, {W: change of fav mid over W s})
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
    m0 = mid(r, side, t0)
    ch = {}
    for w in WINDOWS:
        m1 = mid(r, side, t0 - w)
        ch[w] = None if (m0 is None or m1 is None) else m0 - m1
    trades.append((r, side, px, side == res, ch))

pnl = lambda px, won: (10 / px if won else 0.0) - 10 - fee(10 / px, px)
day = lambda r: datetime.fromtimestamp(r, timezone.utc).strftime("%m-%d")
hour = lambda r: datetime.fromtimestamp(r, timezone.utc).hour

print(f"{len(trades)} trades on {len(set(day(x[0]) for x in trades))} days "
      f"({', '.join(sorted(set(day(x[0]) for x in trades)))})")
tot = sum(pnl(px, w) for _, _, px, w, _ in trades)
wr = sum(x[3] for x in trades) / len(trades)
print(f"all trades: P&L {tot:+.2f}, won {wr:.1%}, per trade {tot / len(trades):+.3f}\n")

# win rate by how much the favourite moved over the 30 s before entry
print("favourite mid change over 30 s before entry -> trades, win rate, avg entry, P&L")
bins = [(-1, -0.20), (-0.20, -0.10), (-0.10, -0.05), (-0.05, 0.0), (0.0, 0.05), (0.05, 0.10), (0.10, 0.20), (0.20, 1)]
for lo, hi in bins:
    sub = [x for x in trades if x[4][30] is not None and lo < x[4][30] <= hi]
    if sub:
        p = sum(pnl(x[2], x[3]) for x in sub)
        print(f"  ({lo:+.2f}, {hi:+.2f}]  {len(sub):4d}  won {sum(x[3] for x in sub) / len(sub):.0%}  "
              f"entry {sum(x[2] for x in sub) / len(sub) * 100:.0f}c  P&L {p:+8.2f}  per trade {p / len(sub):+.2f}")
print(f"  (no 30 s data) {sum(1 for x in trades if x[4][30] is None)}")


def evaluate(sub, w, x):
    keep = [t for t in sub if t[4][w] is None or t[4][w] > -x]
    skip = [t for t in sub if t[4][w] is not None and t[4][w] <= -x]
    pk = sum(pnl(t[2], t[3]) for t in keep)
    ps = sum(pnl(t[2], t[3]) for t in skip)
    return keep, skip, pk, ps


print("\nrule: skip if the favourite fell by >= X over the last W s  (P&L of kept trades; 'skipped' = P&L given up)")
for w in WINDOWS:
    for x in (0.05, 0.10, 0.15, 0.20):
        keep, skip, pk, ps = evaluate(trades, w, x)
        if not skip:
            continue
        ws = sum(t[3] for t in skip) / len(skip)
        days = collections.defaultdict(float)
        for t in keep:
            days[day(t[0])] += pnl(t[2], t[3])
        base_days = collections.defaultdict(float)
        for t in trades:
            base_days[day(t[0])] += pnl(t[2], t[3])
        better = sum(days[d] > base_days[d] for d in base_days)
        print(f"  W={w:2d}s X={x * 100:2.0f}c  keep {len(keep):4d}  P&L {pk:+8.2f} ({pk - tot:+7.2f} vs all)  "
              f"skipped {len(skip):3d} won {ws:.0%} worth {ps:+7.2f}  better on {better}/{len(base_days)} days")

# split halves: is the best-looking setting stable?
half = sorted(trades)[len(trades) // 2][0]
print(f"\nsplit at {datetime.fromtimestamp(half, timezone.utc):%m-%d %H:%M} UTC: change vs taking every trade")
for w in (10, 20, 30, 45):
    for x in (0.10, 0.15, 0.20):
        a = [t for t in trades if t[0] < half]
        b = [t for t in trades if t[0] >= half]
        _, sa, _, psa = evaluate(a, w, x)
        _, sb, _, psb = evaluate(b, w, x)
        print(f"  W={w:2d}s X={x * 100:2.0f}c  first half {-psa:+7.2f} ({len(sa)} skipped)   "
              f"second half {-psb:+7.2f} ({len(sb)} skipped)")

# same, inside the LATE-F hours (00-12 UTC)
print("\nonly 00-12 UTC (the hours LATE-F trades):")
am = [t for t in trades if hour(t[0]) < 12]
tam = sum(pnl(t[2], t[3]) for t in am)
print(f"  all {len(am)} trades P&L {tam:+.2f}, won {sum(t[3] for t in am) / len(am):.1%}")
for w in (10, 20, 30, 45):
    for x in (0.10, 0.15, 0.20):
        keep, skip, pk, ps = evaluate(am, w, x)
        if skip:
            print(f"  W={w:2d}s X={x * 100:2.0f}c  skipped {len(skip):3d} won {sum(t[3] for t in skip) / len(skip):.0%}"
                  f"  change {-ps:+7.2f}")

# the two Dec 2 losses
for r in (1796205600, 1796206800):
    t = next((t for t in trades if t[0] == r), None)
    if t:
        print(f"\n{datetime.fromtimestamp(r, timezone.utc):%m-%d %H:%M} {t[1]} @ {t[2]} won={t[3]} "
              + " ".join(f"{w}s:{(v or 0) * 100:+.0f}c" for w, v in t[4].items()))
