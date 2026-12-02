"""WHOLE-ROUND + SUDDEN-MOVE test of the sure-trade idea (user's questions 2026-12-02 ~21:10 UTC, fixed before running).

Q1  Is the gap worth buying at ANY moment of the round, not only 120-60 s left? Windows 270-180, 180-120, 120-60 s.
Q2  When our chance is high but the price is low, does the market maybe know something? Split the signals by:
      SIDE-DROP  our side's ask fell by >= 5c over the last 5 s (the market is selling it right now)
      JUMP       the coin moved more than 3 sigma*sqrt(5) over the last 5 s (a sudden move)
      BIG GAP    the gap (our chance - price) is 25c or more
Rule as before: our chance >= 0.80 and ask <= chance - 0.10 (ask <= 97c), first such second in the window,
buy at the ask at that second (delay 0) or 1 s later (delay 1), hold to the official result.

Earlier note: STRESS TEST of research/pm_sure_trade_test.py (2026-12-02 ~21:00 UTC, fixed before running).

The first run passed 16 of 110 lines (3 expected by luck), best in the 120-60 s window. Before building a bot,
check that the edge is not an artefact of the recorded data:
  DELAY   a real bot sees the chance at second t and buys 1-3 s later: buy at the ask at t+d (d = 0, 1, 2, 3),
          whatever it is then (skip if over 97c)
  FRESH   only signals where the quote seen at t is at most 1 s old (not a stale price)
  DEPTH   dollars on offer within 1c of the ask we pay (last depth snapshot within 5 s)
  DAYS    result per day
Configs: 120-60 s left with (margin 10c, fair >= 0.80) and (margin 5c, fair >= 0.90); coins all / btc / eth.
The 30-5 s window is NOT used: its trades paid ~40-55c while the model said 90%+ and won only ~55-65%, a sign of
bad last-second quotes, not an edge.

Original notes:
User's goal 2026-12-02: do not trade every round - trade only when we are nearly SURE, i.e. when the price is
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
TOK_END = {t: r + 300 for (c, r, sd), t in TOK.items()}

QT, QA = {}, {}
DEP = collections.defaultdict(list)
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
    for ts, tok, asks in D.execute("select ts, tok, asks from depth"):
        e = TOK_END.get(tok)
        if e is not None and e - 130 <= ts <= e - 50:          # only the window this test trades in
            DEP[tok].append((ts, asks))
    for coin, ts, p in D.execute("select coin, ts_recv, price from prices where source='binance'"):
        PX[coin][int(ts)] = p
    print(f"loaded {f.split('/')[-1]}", file=sys.stderr)


def ask_age(coin, r, side, ts):
    tok = TOK.get((coin, r, side))
    if tok not in QT:
        return None, None
    i = bisect.bisect_right(QT[tok], ts) - 1
    if i < 0 or ts - QT[tok][i] > 3:
        return None, None
    a = QA[tok][i]
    return (a if a > 0 else None), ts - QT[tok][i]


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


for v in DEP.values():
    v.sort()
DT = {k: [x[0] for x in v] for k, v in DEP.items()}


def depth_near(coin, r, side, ts, price):
    tok = TOK.get((coin, r, side))
    if tok not in DEP:
        return None
    i = bisect.bisect_right(DT[tok], ts) - 1
    if i < 0 or ts - DT[tok][i] > 5:
        return None
    tot = 0.0
    for lvl in (DEP[tok][i][1] or "").split(","):
        if ":" in lvl:
            p, s = map(float, lvl.split(":"))
            if p <= price + 0.01:
                tot += p * s
    return tot


WINDOWS = ((270, 180), (180, 120), (120, 60))
T = collections.defaultdict(list)
for (coin, r), rd in sorted(RD.items(), key=lambda kv: kv[0][1]):
    s = series(coin, r - 360, rd["end"])
    if s is None:
        continue
    base = r - 360
    off = statistics.fmean(s[300:360]) - rd["K"]
    done = set()
    for tau in range(270, 59, -1):
        t = rd["end"] - tau
        win = s[t - base - 300:t - base + 1]
        d = [b - a for a, b in zip(win, win[1:])]
        sig = math.sqrt(sum(x * x for x in d) / len(d)) if d else 0
        if sig <= 0:
            continue
        mean, sd = s[t - base] - off, sig * math.sqrt(tau - 40)
        pu = Phi((mean - rd["K"]) / sd)
        jump = abs(s[t - base] - s[t - base - 5]) > 3 * sig * math.sqrt(5)
        wnd = next((w for w in WINDOWS if w[1] <= tau <= w[0]), None)
        if wnd is None or wnd in done:
            continue
        for side, fair in (("UP", pu), ("DOWN", 1 - pu)):
            a, age = ask_age(coin, r, side, t)
            if a is None or a > 0.97 or age > 1 or fair < 0.80 or a > fair - 0.10:
                continue
            a5 = ask(coin, r, side, t - 5)
            drop = a5 is not None and a5 - a >= 0.05
            done.add(wnd)
            for dl in (0, 1):
                p = ask(coin, r, side, t + dl)
                if p is None or p > 0.97:
                    continue
                n = 10 / p; won = side == rd["res"]
                T[(wnd, dl)].append(dict(coin=coin, r=r, p=p, won=won, drop=drop, jump=jump, gap=fair - a,
                                         pnl=(n if won else 0) - 10 - rd["rate"] * p * (1 - p) * n))
            break
rs = sorted({x["r"] for v in T.values() for x in v}); SPLIT = rs[int(len(rs) * 0.6)]


def line(name, X):
    if len(X) < 10:
        print(f"    {name:34s} n={len(X)} (too few)"); return
    pn = [x["pnl"] for x in X]; mu = sum(pn) / len(X); se = statistics.pstdev(pn) / math.sqrt(len(X))
    a = [x["pnl"] for x in X if x["r"] < SPLIT]; b = [x["pnl"] for x in X if x["r"] >= SPLIT]
    print(f"    {name:34s} n={len(X):4d} won {sum(x['won'] for x in X) / len(X):5.1%} paid {statistics.fmean(x['p'] for x in X) * 100:4.1f}c "
          f"${mu:+5.2f}/trade (t={mu / se if se else 0:+4.1f}) first60% ${sum(a) / max(1, len(a)):+5.2f} last40% ${sum(b) / max(1, len(b)):+5.2f}")


for wnd in WINDOWS:
    for dl in (0, 1):
        X = T[(wnd, dl)]
        print(f"\n=== {wnd[0]}-{wnd[1]} s left, delay {dl} s")
        for coin in ("all", "btc", "eth", "sol", "xrp"):
            line(coin, [x for x in X if coin == "all" or x["coin"] == coin])
        line("our side's ask just DROPPED 5c+", [x for x in X if x["drop"]])
        line("no drop", [x for x in X if not x["drop"]])
        line("coin JUMPED in the last 5 s", [x for x in X if x["jump"]])
        line("no jump", [x for x in X if not x["jump"]])
        line("BIG gap (25c+)", [x for x in X if x["gap"] >= 0.25])
        line("gap 10-25c", [x for x in X if x["gap"] < 0.25])
