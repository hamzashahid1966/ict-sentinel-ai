"""User's goal 2026-12-02: do not trade every round - trade only when we are nearly SURE, i.e. when the price is
clearly too cheap for how likely the side is to win.

PRE-REGISTERED 2026-12-02 ~20:45 UTC, before the first run. Research only; places no orders.

Idea: Polymarket settles a 5-minute round on the Chainlink 60-second TWAP at the close (the same TWAP is the next
round's price to beat). In the last minute part of that average is already fixed, so the result can be much more
certain than the coin's spot price alone suggests. If the order book lags, a side can still be on sale below its
real chance. We compute our own fair chance and buy only when the ask is clearly below it.

FAIR CHANCE at second t, tau = seconds left:
  K      the round's price to beat (rounds.db, official)
  S(t)   Chainlink estimate = Binance price - offset, offset = Binance 60 s average before the round opened - K
         (the recorder saved Binance only; the offset is checked against each round's real final price below)
  sigma  RMS of 1-second Binance moves over the previous 5 minutes
  final  = w_known * A + w_left * F, A = average of S already inside the last-60 s window (if tau < 60),
           F ~ Normal(S(t), sigma^2 * v): v = tau / 3 for tau < 60 (average of the rest of a random walk),
           v = tau - 40 for tau >= 60
  P(UP)  = Phi((E[final] - K) / sd(final)); P(DOWN) = 1 - P(UP)
TRADE: in the window, the first second where a side has fair >= MINFAIR and ask <= fair - MARGIN and ask <= 0.97:
       buy $10 at the ask, taker fee rate*p*(1-p)/share (BTC 0.05, others 0.01), hold to the official result.
GRID:  windows 120-60, 60-30, 30-5 s left; MARGIN 0.05 / 0.10 / 0.15; MINFAIR 0.80 / 0.90 / 0.95; per coin and pooled.
CHECKS: (1) the offset: predicted final vs the real next price to beat; (2) calibration: when the model says 90%,
        does that side win about 90%?
PASS RULE (as the other tests): money per trade > 0 in the first 60% and the last 40% (>= 40 trades), and
mean / standard error >= 2. About 100 lines are tested, so ~3 can pass by luck.
"""
import bisect
import collections
import json
import math
import sqlite3
import statistics
import sys
from array import array
from datetime import datetime, timezone

Phi = lambda z: 0.5 * (1 + math.erf(z / math.sqrt(2)))
R = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
RD = {}
for coin, r, e, res, k, fs in R.execute(
        "select coin, round_ts, end_ts, result, price_to_beat, fee_schedule from rounds "
        "where tf='5m' and result in ('UP','DOWN') and price_to_beat is not null"):
    RD[(coin, r)] = dict(coin=coin, r=r, end=e, res=res, K=k, rate=json.loads(fs).get("rate", 0.05) if fs else 0.05)
TOK = {(c, r, s): t for t, c, r, s in R.execute("select tok, coin, round_ts, side from tokens where tf='5m'")}
WANT = set(TOK.values())

QT, QA = {}, {}
PX = collections.defaultdict(dict)            # coin -> second -> last Binance price in that second
for f in sys.argv[1:]:
    D = sqlite3.connect(f"file:{f}?mode=ro" + ("" if f.startswith("real_data") else "&immutable=1"), uri=True)
    last = {}
    for tok, ts, ask in D.execute("select tok, ts_recv, ask from quotes"):
        if tok in WANT:
            last[(tok, int(ts))] = ask
    for (tok, s), a in sorted(last.items(), key=lambda kv: kv[0][1]):
        if tok not in QT:
            QT[tok], QA[tok] = array("d"), array("d")
        QT[tok].append(s); QA[tok].append(a if a is not None else -1)
    for coin, ts, p in D.execute("select coin, ts_recv, price from prices where source='binance'"):
        PX[coin][int(ts)] = p
    print(f"loaded {f.split('/')[-1]}", file=sys.stderr)


def ask(coin, r, side, ts):
    tok = TOK.get((coin, r, side))
    if tok not in QT:
        return None
    i = bisect.bisect_right(QT[tok], ts) - 1
    if i < 0 or ts - QT[tok][i] > 3:
        return None
    a = QA[tok][i]
    return a if a > 0 else None


def series(coin, a, b):
    """Binance price each second from a to b (carry the last price forward); None if more than 5 s missing at once."""
    P = PX[coin]
    out, last, gap = [], None, 0
    for s in range(a - 10, b + 1):
        if s in P:
            last, gap = P[s], 0
        else:
            gap += 1
        if s >= a:
            if last is None or gap > 5:
                return None
            out.append(last)
    return out


rows_cal = []          # (fair, won) for calibration
offset_err = []
trades = collections.defaultdict(list)
WINDOWS = ((120, 60), (60, 30), (30, 5))
MARGINS = (0.05, 0.10, 0.15)
MINFAIRS = (0.80, 0.90, 0.95)
for (coin, r), rd in sorted(RD.items(), key=lambda kv: kv[0][1]):
    s = series(coin, r - 360, rd["end"])
    if s is None:
        continue
    base = r - 360                                   # s[i] is the price at second base + i
    at = lambda t: s[t - base]
    off = statistics.fmean(s[300:360]) - rd["K"]     # Binance average over the 60 s before the open, minus K
    nxt = RD.get((coin, rd["end"]))
    if nxt:
        offset_err.append((coin, statistics.fmean(s[-60:]) - off - nxt["K"]))
    done = set()
    for tau in range(120, 4, -1):
        t = rd["end"] - tau
        win = [w for w in s[t - base - 300:t - base + 1]]
        d = [b - a for a, b in zip(win, win[1:])]
        sig = math.sqrt(sum(x * x for x in d) / len(d)) if d else 0
        if sig <= 0:
            continue
        S = at(t) - off
        if tau < 60:
            known = [x - off for x in s[rd["end"] - 60 - base:t - base + 1]]
            wk = len(known) / 60
            mean = wk * statistics.fmean(known) + (1 - wk) * S
            sd = (1 - wk) * sig * math.sqrt(tau / 3)
        else:
            mean, sd = S, sig * math.sqrt(tau - 40)
        pu = Phi((mean - rd["K"]) / sd) if sd > 0 else (1.0 if mean > rd["K"] else 0.0)
        if tau in (90, 45, 15):
            rows_cal.append((coin, tau, pu, rd["res"] == "UP"))
        for side, fair in (("UP", pu), ("DOWN", 1 - pu)):
            a = ask(coin, r, side, t)
            if a is None or a > 0.97:
                continue
            for (wh, wl) in WINDOWS:
                if not wl <= tau <= wh:
                    continue
                for m in MARGINS:
                    for mf in MINFAIRS:
                        key = (wh, wl, m, mf)
                        if key in done or fair < mf or a > fair - m:
                            continue
                        done.add(key)
                        n = 10 / a; won = side == rd["res"]
                        trades[key].append(dict(coin=coin, r=r, p=a, fair=fair, won=won,
                                                pnl=(n if won else 0) - 10 - rd["rate"] * a * (1 - a) * n))

print("CHECK 1 - offset: predicted final price minus the real next price to beat")
for c in ("btc", "eth", "sol", "xrp"):
    e = sorted(abs(x) for cc, x in offset_err if cc == c)
    if e:
        print(f"  {c}: median miss {e[len(e) // 2]:.4g}, 90% within {e[int(len(e) * .9)]:.4g}  ({len(e)} rounds)")
print("\nCHECK 2 - calibration (model's chance for UP vs how often UP won):")
for tau in (90, 45, 15):
    print(f"  {tau} s left:")
    for lo, hi in ((0, .1), (.1, .3), (.3, .7), (.7, .9), (.9, 1.01)):
        x = [w for _, tt, p, w in rows_cal if tt == tau and lo <= p < hi]
        ps = [p for _, tt, p, w in rows_cal if tt == tau and lo <= p < hi]
        if x:
            print(f"    model {lo:.0%}-{min(hi, 1):.0%}: n={len(x):4d} model avg {statistics.fmean(ps):5.1%}  UP won {sum(x) / len(x):5.1%}")

rs = sorted({r for v in trades.values() for t in v for r in [t["r"]]})
SPLIT = rs[int(len(rs) * 0.6)] if rs else 0
print(f"\nTRADES (split at {datetime.fromtimestamp(SPLIT, timezone.utc):%m-%d %H:%M} UTC):")
npass = nlines = 0
for key in sorted(trades):
    wh, wl, m, mf = key
    for coin in ("all", "btc", "eth", "sol", "xrp"):
        T = [t for t in trades[key] if coin == "all" or t["coin"] == coin]
        if len(T) < 20:
            continue
        nlines += 1
        pn = [t["pnl"] for t in T]; mu = sum(pn) / len(T)
        se = statistics.pstdev(pn) / math.sqrt(len(T))
        a = [t["pnl"] for t in T if t["r"] < SPLIT]; b = [t["pnl"] for t in T if t["r"] >= SPLIT]
        ok = len(b) >= 40 and a and sum(a) > 0 and sum(b) > 0 and se > 0 and mu / se >= 2
        npass += ok
        print(f"  {wh:3d}-{wl:2d}s margin {m * 100:2.0f}c fair>={mf:.2f} {coin:3s} n={len(T):4d} won {sum(t['won'] for t in T) / len(T):5.1%} "
              f"model {statistics.fmean(t['fair'] for t in T):5.1%} paid {statistics.fmean(t['p'] for t in T) * 100:4.1f}c  "
              f"${mu:+5.2f}/trade (t={mu / se if se else 0:+4.1f}) first60% ${sum(a) / max(1, len(a)):+5.2f} "
              f"last40% ${sum(b) / max(1, len(b)):+5.2f} (n={len(b)}){'  <== PASSES' if ok else ''}")
print(f"\n{npass} of {nlines} lines pass; about {nlines * 0.025:.0f} would pass by luck")
