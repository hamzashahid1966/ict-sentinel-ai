"""User's question 2026-12-03: does trading VOLUME warn us of sudden moves? Test it as a filter.

PRE-REGISTERED 2026-12-03 ~05:50 UTC, before running. Research only.
VOLUME at a decision moment (Binance 1-minute candles):
  VR   = volume of the last full minute / median 1-minute volume of the 60 minutes before it
         groups: low < 0.7, normal 0.7-1.5, high 1.5-3, very high >= 3
  RISE = last full minute's volume >= 2x the average of the 5 minutes before it
PART A (60 days, BTCUSDT + ETHUSDT, clock-aligned 5-minute rounds): at 2 minutes and at 3 minutes before the close,
  the side BTC/ETH is on (vs the round's open) has a model chance P = Phi(|move| / (sigma_1m * sqrt(minutes left))),
  sigma_1m = std of 1-minute moves over the previous 60 minutes. For rounds with P 60-95%, compare how often that side
  really won with P, per volume group. A volume group matters if its "won - P" differs from the normal group by
  3+ points on BOTH coins and in both 30-day halves.
PART B (recorded Polymarket books, Nov 27 - Dec 2, BTC + ETH): the real bot rules, bought 1 s after the signal,
  split by VR and RISE at the moment of the signal:
    SURE       270-60 s left, chance >= 0.80, ask <= chance - 10c, ask fell < 5c in the last 5 s
    LATE-FAIR  first moment with 120-90 s left that a side costs 60-80c, bought only if ask <= chance
PART C (60 days): FLIP rounds (big move > 2.5x median of the 12 before, or a 4+ streak): how often the next round
  flipped, by the volume of the round that just ended (its volume / median round volume of the previous 12).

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


import time as _time
import urllib.request as _ur


def klines(sym, start, end):
    K = {}; t = start
    while t < end:
        u = f"https://api.binance.com/api/v3/klines?symbol={sym}&interval=1m&startTime={t * 1000}&limit=1000"
        r = json.load(_ur.urlopen(_ur.Request(u, headers={"User-Agent": "research"}), timeout=20))
        if not r:
            break
        for x in r:
            K[int(x[0]) // 1000] = (float(x[1]), float(x[4]), float(x[5]))      # open, close, volume
        t = int(r[-1][0]) // 1000 + 60
    return K


def vol_at(K, t):
    """VR and RISE using the last full minute before second t."""
    m = t // 60 * 60 - 60
    if m not in K:
        return None, None
    prev = [K[m - 60 * i][2] for i in range(1, 61) if m - 60 * i in K]
    if len(prev) < 40:
        return None, None
    med = statistics.median(prev) or 1e-9
    p5 = [K[m - 60 * i][2] for i in range(1, 6) if m - 60 * i in K]
    return K[m][2] / med, (K[m][2] >= 2 * statistics.fmean(p5)) if p5 else None


def group(vr):
    if vr is None:
        return None
    return "low <0.7" if vr < 0.7 else "normal 0.7-1.5" if vr < 1.5 else "high 1.5-3" if vr < 3 else "very high 3+"


GROUPS = ("low <0.7", "normal 0.7-1.5", "high 1.5-3", "very high 3+")
end = int(_time.time()) // 60 * 60; start = end - 60 * 86400
KL = {c: klines(c.upper() + "USDT", start, end) for c in ("btc", "eth")}
mid = (start + end) // 2

print("=" * 30, "PART A: 60 days - does volume change how often the leading side holds?")
for coin, K in KL.items():
    for left in (3, 2):
        rows = []
        for r in range((start // 300 + 1) * 300 + 3600, end - 300, 300):
            if not all(r + 60 * i in K for i in range(5)):
                continue
            d = [K[r - 60 * i][1] - K[r - 60 * i][0] for i in range(1, 61) if r - 60 * i in K]
            if len(d) < 40:
                continue
            sig = statistics.pstdev(d) or 1e-9
            o = K[r][0]; px = K[r + 60 * (5 - left) - 60][1]; cl = K[r + 240][1]
            if px == o:
                continue
            P = Phi(abs(px - o) / (sig * math.sqrt(left)))
            if not 0.60 <= P <= 0.95:
                continue
            vr, rise = vol_at(K, r + 60 * (5 - left))
            if vr is None:
                continue
            rows.append((r, P, (cl - o) * (px - o) > 0, group(vr), rise))
        print(f"\n  {coin.upper()} at {left} min left: {len(rows)} rounds with the leader at 60-95%")
        for g in GROUPS + ("RISE (last minute 2x+)",):
            X = [x for x in rows if (x[4] if g.startswith("RISE") else x[3] == g)]
            if len(X) < 50:
                continue
            w = sum(x[2] for x in X) / len(X); p = statistics.fmean(x[1] for x in X)
            a = [x for x in X if x[0] < mid]; b = [x for x in X if x[0] >= mid]
            ga = sum(x[2] for x in a) / len(a) - statistics.fmean(x[1] for x in a) if a else 0
            gb = sum(x[2] for x in b) / len(b) - statistics.fmean(x[1] for x in b) if b else 0
            print(f"    {g:24s} n={len(X):5d} leader won {w:5.1%} model said {p:5.1%}  won-model {w - p:+5.1%}  "
                  f"(first 30 days {ga:+5.1%}, last 30 days {gb:+5.1%})")

print("\n" + "=" * 30, "PART C: 60 days - FLIP rounds by the volume of the round that just ended")
for coin, K in KL.items():
    R5 = []
    for r in range((start // 300 + 1) * 300, end - 300, 300):
        if all(r + 60 * i in K for i in range(5)):
            R5.append((r, K[r + 240][1] >= K[r][0], abs(K[r + 240][1] - K[r][0]), sum(K[r + 60 * i][2] for i in range(5))))
        else:
            R5.append(None)
    out = collections.defaultdict(list)
    for i in range(13, len(R5) - 1):
        a, b = R5[i], R5[i + 1]
        prev = [x for x in R5[i - 12:i] if x]
        if not a or not b or len(prev) < 8:
            continue
        big = a[2] > 2.5 * statistics.median(x[2] for x in prev)
        run = 1
        for k in range(1, 4):
            x = R5[i - k]
            if x and x[1] == a[1]:
                run += 1
            else:
                break
        if not (big or run >= 4):
            continue
        vr = a[3] / (statistics.median(x[3] for x in prev) or 1e-9)
        g = "volume low (<1x)" if vr < 1 else "volume normal (1-2x)" if vr < 2 else "volume high (2-4x)" if vr < 4 else "volume very high (4x+)"
        out[g].append((a[0], b[1] != a[1]))
    print(f"  {coin.upper()}:")
    for g in ("volume low (<1x)", "volume normal (1-2x)", "volume high (2-4x)", "volume very high (4x+)"):
        X = out[g]
        if X:
            fa = [x[1] for x in X if x[0] < mid]; fb = [x[1] for x in X if x[0] >= mid]
            print(f"    {g:24s} n={len(X):5d} next round flipped {sum(x[1] for x in X) / len(X):5.1%}  "
                  f"(first 30 days {sum(fa) / max(1, len(fa)):5.1%}, last 30 days {sum(fb) / max(1, len(fb)):5.1%})")

print("\n" + "=" * 30, "PART B: recorded books - the real bot rules, bought 1 s late, by volume at the signal")
T = collections.defaultdict(list)
for (coin, r), rd in sorted(RD.items(), key=lambda kv: kv[0][1]):
    if coin not in KL:
        continue
    s = series(coin, r - 360, rd["end"])
    if s is None:
        continue
    base = r - 360
    off = statistics.fmean(s[300:360]) - rd["K"]
    done = set()
    late_seen = False
    for tau in range(270, 59, -1):
        t = rd["end"] - tau
        win = s[t - base - 300:t - base + 1]
        dd = [y - x for x, y in zip(win, win[1:])]
        sig = math.sqrt(sum(x * x for x in dd) / len(dd)) if dd else 0
        if sig <= 0:
            continue
        pu = Phi((s[t - base] - off - rd["K"]) / (sig * math.sqrt(tau - 40)))
        for side, fair in (("UP", pu), ("DOWN", 1 - pu)):
            a, age = ask_age(coin, r, side, t)
            if a is None:
                continue
            rules = []
            if "SURE" not in done and age <= 1 and fair >= 0.80 and a <= min(0.97, fair - 0.10):
                a5 = ask(coin, r, side, t - 5)
                if not (a5 is not None and a5 - a >= 0.05):
                    rules.append("SURE")
            if not late_seen and 90 <= tau <= 120 and 0.60 <= a <= 0.80:
                other = ask(coin, r, "DOWN" if side == "UP" else "UP", t)
                if other is None or not (0.60 <= other <= 0.80 and other > a):
                    late_seen = True
                    if a <= fair:
                        rules.append("LATE-FAIR")
            for rule in rules:
                done.add(rule)
                p = ask(coin, r, side, t + 1)
                if p is None or p > 0.97:
                    continue
                vr, rise = vol_at(KL[coin], t)
                n = 10 / p; won = side == rd["res"]
                T[rule].append(dict(coin=coin, r=r, p=p, won=won, g=group(vr), rise=rise,
                                    pnl=(n if won else 0) - 10 - rd["rate"] * p * (1 - p) * n))
for rule in ("SURE", "LATE-FAIR"):
    X = T[rule]
    print(f"\n  {rule}: {len(X)} trades")
    for g in GROUPS + ("RISE (last minute 2x+)", "no rise"):
        Y = [x for x in X if (x["rise"] if g.startswith("RISE") else (x["rise"] is False) if g == "no rise" else x["g"] == g)]
        if not Y:
            continue
        pn = [y["pnl"] for y in Y]; mu = sum(pn) / len(Y)
        se = statistics.pstdev(pn) / math.sqrt(len(Y)) if len(Y) > 1 else 0
        print(f"    {g:24s} n={len(Y):4d} won {sum(y['won'] for y in Y) / len(Y):5.1%} paid {statistics.fmean(y['p'] for y in Y) * 100:4.1f}c "
              f"${mu:+5.2f}/trade (t={mu / se if se else 0:+4.1f})")
