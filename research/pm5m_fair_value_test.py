"""Idea (2026-11-30): stop guessing from the previous round. In the last 30-90 s, the real BTC price already
tells how likely UP is: compare BTC now with the round's start price, scaled by how much BTC moves in the
time left. Buy only when the market sells that side clearly below this fair chance.

fair P(UP) = Phi( (spot - start) / (sigma * sqrt(seconds_left)) )
  spot   = last Chainlink price + Binance move since that Chainlink print (Polymarket settles on Chainlink)
  sigma  = std of 1-second Binance moves over the previous 5 minutes
Trade: at 90, 60 or 30 s before the close (first moment that qualifies), buy side S for $10 at its ask if
fair(S) - ask(S) >= margin and ask <= 0.97. Taker fee 0.05*p*(1-p) per share. Held to the official result.
Data: real_data/market_rec (recorded real order books and prices), BTC 5-minute and 15-minute rounds.
"""
import bisect
import collections
import math
import sqlite3
import sys

ROUNDS = "real_data/market_rec/rounds.db"
DAYS = sys.argv[1:]          # day .db files (decompressed)
RATE = 0.05


def phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


R = sqlite3.connect(f"file:{ROUNDS}?mode=ro", uri=True)
rounds = {(tf, r): (res, ptb) for tf, r, res, ptb in
          R.execute("select tf, round_ts, result, price_to_beat from rounds where coin='btc' and tf in ('5m','15m')")}
toks = {(tf, r, side): t for t, tf, r, side in
        R.execute("select tok, tf, round_ts, side from tokens where coin='btc' and tf in ('5m','15m')")}
want = set(toks.values())

Q = collections.defaultdict(list)
bn, cl = [], []
for f in DAYS:
    D = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
    for tok, ts, bid, ask in D.execute("select tok, ts_recv, bid, ask from quotes"):
        if tok in want:
            Q[tok].append((ts, bid, ask))
    for ts, src, p in D.execute("select ts_recv, source, price from prices where coin='btc'"):
        (bn if src == "binance" else cl if src == "chainlink" else []).append((ts, p))
for v in Q.values():
    v.sort()
QT = {k: [x[0] for x in v] for k, v in Q.items()}
bn.sort(); cl.sort()
bnt, clt = [x[0] for x in bn], [x[0] for x in cl]
print(f"quotes for {len(Q)} tokens, binance {len(bn)}, chainlink {len(cl)} prices")


def last(ts_list, rows, t, max_age):
    i = bisect.bisect_right(ts_list, t) - 1
    if i < 0 or t - ts_list[i] > max_age:
        return None
    return rows[i]


def spot(t):
    c = last(clt, cl, t, 120)
    b_now = last(bnt, bn, t, 10)
    if not c or not b_now:
        return None
    b_then = last(bnt, bn, c[0], 10)
    return c[1] + (b_now[1] - b_then[1]) if b_then else c[1]


def sigma(t):
    i0, i1 = bisect.bisect_left(bnt, t - 300), bisect.bisect_right(bnt, t)
    pts, nxt = [], t - 300
    for k in range(i0, i1):                     # one price per second
        if bn[k][0] >= nxt:
            pts.append(bn[k][1]); nxt = bn[k][0] + 1
    if len(pts) < 100:
        return None
    d = [b - a for a, b in zip(pts, pts[1:])]
    m = sum(d) / len(d)
    return math.sqrt(sum((x - m) ** 2 for x in d) / len(d)) or None


def ask(tf, r, side, t):
    tok = toks.get((tf, r, side))
    if tok not in Q:
        return None
    q = last(QT[tok], Q[tok], t, 60)
    return q[2] if q and q[2] and 0 < q[2] < 1 else None


def run(tf, margin, checks=(90, 60, 30)):
    L = 300 if tf == "5m" else 900
    out, calib = [], []
    for (t_f, r), (res, ptb) in sorted(rounds.items()):
        if t_f != tf or res not in ("UP", "DOWN") or not ptb:
            continue
        for left in checks:
            t = r + L - left
            s, sg = spot(t), sigma(t)
            if s is None or sg is None:
                continue
            p_up = phi((s - ptb) / (sg * math.sqrt(left)))
            for side, p in (("UP", p_up), ("DOWN", 1 - p_up)):
                a = ask(tf, r, side, t)
                if a is None or a > 0.97:
                    continue
                if left == checks[0]:
                    calib.append((p, a, side == res))
                if p - a >= margin:
                    n = 10 / a
                    pnl = (n if side == res else 0) - 10 - RATE * a * (1 - a) * n
                    out.append((r, left, side, a, p, side == res, pnl))
                    break
            else:
                continue
            break
    return out, calib


for tf in ("5m", "15m"):
    print(f"\n== BTC {tf}")
    for margin in (0.03, 0.05, 0.08, 0.12):
        o, calib = run(tf, margin)
        if not o:
            print(f"  margin {margin:.2f}: no trades"); continue
        tot = sum(x[6] for x in o); w = sum(x[5] for x in o)
        days = collections.defaultdict(float)
        for x in o:
            days[int(x[0] // 86400)] += x[6]
        print(f"  margin {margin:.2f}: {len(o):4d} trades  won {w / len(o):4.0%}  avg price {sum(x[3] for x in o) / len(o) * 100:4.1f}c"
              f"  avg fair {sum(x[4] for x in o) / len(o) * 100:4.1f}%  P&L {tot:+8.2f}  per trade {tot / len(o):+.2f}"
              f"  green days {sum(v > 0 for v in days.values())}/{len(days)}")
    # calibration at 90 s: does the market price or the fair chance predict better?
    o, calib = run(tf, 9.0)
    if calib:
        for name, idx in (("market ask", 1), ("fair chance", 0)):
            bins = collections.defaultdict(lambda: [0, 0])
            for c in calib:
                b = min(9, int(c[idx] * 10)); bins[b][0] += c[2]; bins[b][1] += 1
            print(f"  calibration ({name}, 90 s left): " + "  ".join(
                f"{b * 10}-{b * 10 + 10}%: won {v[0] / v[1]:.0%} ({v[1]})" for b, v in sorted(bins.items()) if v[1] >= 10))
        brier_m = sum((c[1] - c[2]) ** 2 for c in calib) / len(calib)
        brier_f = sum((c[0] - c[2]) ** 2 for c in calib) / len(calib)
        print(f"  accuracy score (lower is better): market {brier_m:.4f}  fair chance {brier_f:.4f}  ({len(calib)} prices)")
