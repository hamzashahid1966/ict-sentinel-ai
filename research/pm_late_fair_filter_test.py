"""User's request 2026-12-03: make the LATE-FAVOURITE rule profitable, from the data.

PRE-REGISTERED 2026-12-03 ~05:20 UTC, before running. Research only.
The late rule buys the 60-80c favourite with 120-90 s left, whatever the price says. The SURE test showed the
market's price is usually right, and money comes only when the price is BELOW the real chance. So split the late
rule's own trades by GAP = our chance (Chainlink-settlement model, as pm_sure_trade_test.py) - the ask paid:
  gap < 0 (price above our chance), 0-5c, 5-10c, 10c+.
A "late + gap >= X" rule is a fix only if it makes money in both halves and at delay 1 s (buy 1 s later).
Also: trades per day, dollars on offer within 1c of the price (how big a stake the book can take), and the
stake needed for about $50 a day.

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


T = collections.defaultdict(list)
for (coin, r), rd in sorted(RD.items(), key=lambda kv: kv[0][1]):
    s = series(coin, r - 360, rd["end"])
    if s is None:
        continue
    base = r - 360
    off = statistics.fmean(s[300:360]) - rd["K"]
    for tau in range(120, 89, -1):
        t = rd["end"] - tau
        hit = None
        for side in ("UP", "DOWN"):
            a, age = ask_age(coin, r, side, t)
            if a is not None and 0.60 <= a <= 0.80 and (hit is None or a > hit[1]):
                hit = (side, a)
        if not hit:
            continue
        side, a = hit
        win = s[t - base - 300:t - base + 1]
        d = [y - x for x, y in zip(win, win[1:])]
        sig = math.sqrt(sum(x * x for x in d) / len(d)) if d else 0
        if sig <= 0:
            break
        pu = Phi((s[t - base] - off - rd["K"]) / (sig * math.sqrt(tau - 40)))
        fair = pu if side == "UP" else 1 - pu
        for dl in (0, 1):
            p = ask(coin, r, side, t + dl)
            if p is None or p > 0.97:
                continue
            n = 10 / p; won = side == rd["res"]
            T[dl].append(dict(coin=coin, r=r, p=p, won=won, gap=fair - a, fair=fair,
                              dep=depth_near(coin, r, side, t + dl, p),
                              pnl=(n if won else 0) - 10 - rd["rate"] * p * (1 - p) * n))
        break
rs = sorted({x["r"] for x in T[0]}); SPLIT = rs[int(len(rs) * 0.6)]
days = len({datetime.fromtimestamp(x["r"], timezone.utc).strftime("%m-%d") for x in T[0]})
hours = len({x["r"] // 3600 for x in T[0]})


def line(name, X):
    if len(X) < 10:
        print(f"    {name:30s} n={len(X)} (too few)"); return
    pn = [x["pnl"] for x in X]; mu = sum(pn) / len(X); se = statistics.pstdev(pn) / math.sqrt(len(X))
    a = [x["pnl"] for x in X if x["r"] < SPLIT]; b = [x["pnl"] for x in X if x["r"] >= SPLIT]
    print(f"    {name:30s} n={len(X):4d} ({len(X) / hours * 24:5.1f}/day) won {sum(x['won'] for x in X) / len(X):5.1%} "
          f"our chance {statistics.fmean(x['fair'] for x in X):5.1%} paid {statistics.fmean(x['p'] for x in X) * 100:4.1f}c "
          f"${mu:+5.2f}/trade (t={mu / se if se else 0:+4.1f}) first60% ${sum(a) / max(1, len(a)):+5.2f} last40% ${sum(b) / max(1, len(b)):+5.2f}")
    return mu, len(X) / hours * 24


print(f"recorded hours with data: {hours} (~{hours / 24:.1f} days)")
res = {}
for dl in (0, 1):
    print(f"\n=== late rule (120-90 s left, 60-80c), buy {'at once' if dl == 0 else '1 s later'}")
    for coin in ("all", "btc", "eth"):
        X = [x for x in T[dl] if coin == "all" or x["coin"] == coin]
        print(f"  {coin}:")
        line("every trade (today's rule)", X)
        line("gap < 0 (price ABOVE our chance)", [x for x in X if x["gap"] < 0])
        line("gap 0-5c", [x for x in X if 0 <= x["gap"] < 0.05])
        line("gap 5-10c", [x for x in X if 0.05 <= x["gap"] < 0.10])
        line("gap 10c+", [x for x in X if x["gap"] >= 0.10])
        for g in (0.0, 0.05, 0.10):
            r_ = line(f"KEEP only gap >= {g * 100:.0f}c", [x for x in X if x["gap"] >= g])
            if r_:
                res[(dl, coin, g)] = r_
deps = sorted(x["dep"] for x in T[1] if x["dep"] is not None and x["gap"] >= 0.05)
if deps:
    print(f"\ndollars on offer within 1c of the price (gap >= 5c, 1 s late): median ${deps[len(deps) // 2]:.0f}, "
          f"25% of trades under ${deps[len(deps) // 4]:.0f}, 10% under ${deps[len(deps) // 10]:.0f}")
print("\nstake needed for about $50 a day (money per $10 trade x trades a day, 1 s late):")
for (dl, coin, g), (mu, perday) in sorted(res.items()):
    if dl == 1 and mu > 0:
        day10 = mu * perday
        print(f"  {coin} gap >= {g * 100:.0f}c: ${day10:+.1f}/day at $10 -> stake ${10 * 50 / day10:.0f} a trade for $50/day")
