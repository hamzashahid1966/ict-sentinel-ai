"""Test: buy the NEXT round in the last seconds of the current round (before it starts).

Idea (user, 2026-11-28): within the last 30 s of a round, the winner is usually clear. Buy that side
of the next round before it opens, while its price is still near 50c, instead of buying ~10 s into
the round at whatever price the market has moved to.

Data: real_data/market_rec (multi-market recorder), which records the next round's book from
~5 min before it opens. Results are Polymarket's official ones.

Strategies, all $10 per trade, held to the result:
  now10   - today's rule: official previous winner, taker buy at r+10 s, only 50-85c
  pre30   - taker buy of the leading side at r-30 s (leader = side priced >= 50c in the current round)
  pre10   - same at r-10 s
  maker49 - at r-30 s rest a buy at 49c on the leader side; filled only if the ask reaches 49c
            before the round opens (no fee, as Polymarket charges takers only)
"""
import bisect
import collections
import sqlite3
import sys

BASE = "real_data/market_rec"
DAY = sys.argv[1] if len(sys.argv) > 1 else "2026-11-28"
STAKE = 10.0

R = sqlite3.connect(f"file:{BASE}/rounds.db?mode=ro", uri=True)
D = sqlite3.connect(f"file:{BASE}/days/{DAY}.db?mode=ro", uri=True)

rounds = {}
for coin, tf, r, res in R.execute("select coin, tf, round_ts, result from rounds where tf in ('5m','15m')"):
    rounds[(coin, tf, r)] = res
tokens = {}
for tok, coin, tf, r, side in R.execute("select tok, coin, tf, round_ts, side from tokens where tf in ('5m','15m')"):
    tokens[(coin, tf, r, side)] = tok
want = set(tokens.values())

Q = collections.defaultdict(list)          # tok -> [(ts, bid, ask)]
for tok, ts, bid, ask in D.execute("select tok, ts_recv, bid, ask from quotes"):
    if tok in want:
        Q[tok].append((ts, bid, ask))
for v in Q.values():
    v.sort()
QT = {k: [x[0] for x in v] for k, v in Q.items()}


def quote(tok, t):
    """Last (bid, ask) at or before t."""
    if tok not in Q:
        return None
    i = bisect.bisect_right(QT[tok], t) - 1
    if i < 0 or t - QT[tok][i] > 120:
        return None
    _, b, a = Q[tok][i]
    return b, a


def min_ask(tok, t0, t1):
    if tok not in Q:
        return None
    i, j = bisect.bisect_left(QT[tok], t0), bisect.bisect_right(QT[tok], t1)
    asks = [Q[tok][k][2] for k in range(i, j) if Q[tok][k][2] and Q[tok][k][2] > 0]
    return min(asks) if asks else None


def pnl(p, won, rate):
    sh = STAKE / p
    fee = rate * p * (1 - p) * sh
    return (sh - STAKE - fee) if won else (-STAKE - fee)


def run(tf, rate):
    L = 300 if tf == "5m" else 900
    out = collections.defaultdict(list)    # strategy -> [(pnl, won, price)]
    leader_right = leader_n = 0
    for (coin, t, r), res in sorted(rounds.items()):
        if t != tf or res not in ("UP", "DOWN"):
            continue
        prev = rounds.get((coin, tf, r - L))
        up_prev = tokens.get((coin, tf, r - L, "UP"))
        # now10: today's rule
        if prev in ("UP", "DOWN"):
            q = quote(tokens.get((coin, tf, r, prev)), r + 10)
            if q and q[1] and 0.50 <= q[1] <= 0.85:
                out["now10"].append((pnl(q[1], prev == res, rate), prev == res, q[1]))
        # pre-start entries: leader read from the current (previous) round's UP price
        for name, lead_t in (("pre30", 30), ("pre10", 10)):
            qp = quote(up_prev, r - lead_t)
            if not qp or not qp[0] or not qp[1]:
                continue
            mid = (qp[0] + qp[1]) / 2
            lead = "UP" if mid >= 0.5 else "DOWN"
            conf = max(mid, 1 - mid)
            if name == "pre30" and prev in ("UP", "DOWN"):
                leader_n += 1
                leader_right += lead == prev
            qn = quote(tokens.get((coin, tf, r, lead)), r - lead_t)
            if not qn or not qn[1] or qn[1] <= 0 or qn[1] >= 0.99:
                continue
            won = lead == res
            out[name].append((pnl(qn[1], won, rate), won, qn[1]))
            if conf >= 0.85:
                out[name + "_sure"].append((pnl(qn[1], won, rate), won, qn[1]))
            if name == "pre30":
                ma = min_ask(tokens.get((coin, tf, r, lead)), r - 30, r)
                if ma is not None and ma <= 0.49:
                    out["maker49"].append((pnl(0.49, won, 0.0), won, 0.49))
    return out, leader_right, leader_n


for tf in ("5m", "15m"):
    for rate in (0.05, 0.07):
        out, lr, ln = run(tf, rate)
        print(f"\n== {tf}, taker fee rate {rate}  (leader at -30 s was the real winner {lr}/{ln} = {lr / max(ln, 1):.0%})")
        for k in ("now10", "pre30", "pre30_sure", "pre10", "pre10_sure", "maker49"):
            v = out.get(k, [])
            if not v:
                continue
            tot = sum(x[0] for x in v)
            w = sum(x[1] for x in v)
            print(f"  {k:11s} {len(v):4d} trades  won {w / len(v):4.0%}  avg price {sum(x[2] for x in v) / len(v) * 100:4.1f}c"
                  f"  P&L {tot:+8.2f}  per trade {tot / len(v):+.2f}")
