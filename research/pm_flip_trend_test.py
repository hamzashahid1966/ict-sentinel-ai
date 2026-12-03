"""User's question 2026-12-03: FLIP bought UP at 09:25 UTC on a bearish morning and lost. Should FLIP skip
the bounce bet when the bigger trend points the same way as the move it bets against?

PRE-REGISTERED 2026-12-03 ~09:40 UTC, before the first run. Research only; places no orders.

FLIP signal (as the bot): the round that just ended moved > 2.5x the median size of the 12 rounds before it
(needs >= 8 of them), OR it is the 4th+ round in a row the same way. FLIP buys the OTHER side of the next round.

PART A - 61 days of Binance 1-minute candles (BTCUSDT, ETHUSDT), clock-aligned 5-minute rounds (proxy for
Chainlink). d = direction of the signal round (+1 UP, -1 DOWN). sigma = stdev of 5-minute round moves over the
288 rounds (24 h) before the signal round. Trend scores, measured BEFORE the signal round (so the big round itself
does not count), signed so that a positive score means "the trend goes the same way as the move FLIP bets against":
  T1  last hour  = (close before the signal round - close 12 rounds earlier) / (sigma * sqrt(12)) * d
  T4  last 4 h   = (close before the signal round - close 48 rounds earlier) / (sigma * sqrt(48)) * d
Groups: "with" (score > 1), "mild" (0 to 1), "against" (score < 0). Report P(next round flips) per group.
Filters tested:
  F1 skip when T1 > 1      F2 skip when T4 > 1      F3 skip when T1 > 1 or T4 > 1
Money estimate: $10 at 50c, taker fee rate*p*(1-p) per share (BTC 0.05, ETH 0.01), held to the result.
PASS RULE for a filter: the kept signals flip more often than the skipped ones on BOTH coins and in BOTH 30-day
halves, the pooled difference (both coins) has z >= 2, and the kept signals flip >= 52% in both halves.
PART B - the same filters on recorded Polymarket books (Nov 28 - Dec 3), FLIP bought 5-15 s into the round at
40-60c, as the bot. Too few trades to prove anything; reported only as a check.
Usage: python3 research/pm_flip_trend_test.py <recorded day .db files ...>
"""
import bisect
import json
import math
import sqlite3
import ssl
import statistics
import sys
import time
import urllib.request
from array import array

try:
    import certifi
    CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:                                  # noqa: BLE001
    CTX = ssl.create_default_context()


def candles(sym, days=61):
    end = int(time.time()) // 60 * 60; start = end - days * 86400
    K = {}; t = start
    while t < end:
        u = f"https://api.binance.com/api/v3/klines?symbol={sym}&interval=1m&startTime={t * 1000}&limit=1000"
        r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "research"}),
                                             timeout=20, context=CTX))
        if not r:
            break
        for x in r:
            K[int(x[0]) // 1000] = (float(x[1]), float(x[4]))   # open, close
        t = int(r[-1][0]) // 1000 + 60
    return K, start, end


def rounds_from(K, start, end):
    out = []
    s = (start // 300 + 1) * 300
    for r in range(s, end - 300, 300):
        m = [K.get(r + 60 * i) for i in range(5)]
        if None in m:
            out.append(None); continue
        o, c = m[0][0], m[4][1]
        out.append(dict(r=r, up=c >= o, o=o, c=c, move=abs(c - o)))
    return out


def signals(sym):
    """Every FLIP signal with its trend scores and whether the next round flipped."""
    K, start, end = candles(sym)
    R = rounds_from(K, start, end)
    out = []
    run = 0
    for i, a in enumerate(R):
        if not a:
            run = 0; continue
        run = run + 1 if i and R[i - 1] and R[i - 1]["up"] == a["up"] else 1
        if i < 289 or i + 1 >= len(R) or not R[i + 1]:
            continue
        prev12 = [x["move"] for x in R[i - 12:i] if x]
        ratio = a["move"] / (statistics.median(prev12) or 1e-9) if len(prev12) >= 8 else 0
        if not (ratio > 2.5 or run >= 4):
            continue
        day = [x["c"] - x["o"] for x in R[i - 288:i] if x]
        b0, b12, b48 = R[i - 1], R[i - 13], R[i - 49]
        if len(day) < 200 or not (b0 and b12 and b48):
            continue
        sig = statistics.pstdev(day) or 1e-9
        d = 1 if a["up"] else -1
        out.append(dict(r=a["r"], flip=R[i + 1]["up"] != a["up"], dn=not a["up"],
                        t1=(b0["c"] - b12["c"]) / (sig * math.sqrt(12)) * d,
                        t4=(b0["c"] - b48["c"]) / (sig * math.sqrt(48)) * d,
                        why="big" if ratio > 2.5 else "streak"))
    return out, (start + end) // 2


def rate(xs):
    return (sum(x["flip"] for x in xs) / len(xs)) if xs else float("nan")


def money(p, fee):                                  # $ per $10 trade at 50c with flip rate p
    return p * 10 - (1 - p) * 10 - fee * 0.25 * 20


FEE = {"BTCUSDT": 0.05, "ETHUSDT": 0.01}
GROUPS = (("with  (> 1)", lambda v: v > 1), ("mild  (0..1)", lambda v: 0 <= v <= 1), ("against (< 0)", lambda v: v < 0))
FILTERS = (("F1 skip when last hour > 1", lambda x: x["t1"] > 1),
           ("F2 skip when last 4 h > 1", lambda x: x["t4"] > 1),
           ("F3 skip when either > 1", lambda x: x["t1"] > 1 or x["t4"] > 1))

print("=" * 30, "PART A: 60 days of Binance candles, FLIP signals")
SIG = {}
for sym in ("BTCUSDT", "ETHUSDT"):
    S, mid = signals(sym)
    SIG[sym] = (S, mid)
    print(f"\n### {sym}: {len(S)} FLIP signals, next round flipped {rate(S):.1%}  "
          f"(about ${money(rate(S), FEE[sym]):+.2f} per $10 at 50c)")
    for key, nm in (("t1", "last hour before the signal"), ("t4", "last 4 h before the signal")):
        print(f"  {nm} (positive = trend goes WITH the move FLIP bets against):")
        for gname, g in GROUPS:
            xs = [x for x in S if g(x[key])]
            a = [x for x in xs if x["r"] < mid]; b = [x for x in xs if x["r"] >= mid]
            print(f"    {gname:14s} n={len(xs):5d} flipped {rate(xs):5.1%}  first 30 days {rate(a):5.1%}  "
                  f"last 30 days {rate(b):5.1%}")
    for side, keep in (("after a DOWN signal (FLIP buys UP)", lambda x: x["dn"]),
                       ("after an UP signal (FLIP buys DOWN)", lambda x: not x["dn"])):
        xs = [x for x in S if keep(x)]
        w = [x for x in xs if x["t1"] > 1]
        print(f"  {side}: n={len(xs)} flipped {rate(xs):.1%}; when the last hour was > 1 the same way: "
              f"n={len(w)} flipped {rate(w):.1%}")

print("\n--- filters")
for fname, skip in FILTERS:
    print(f"\n  {fname}")
    ok = True
    kept_all, skip_all = [], []
    for sym in ("BTCUSDT", "ETHUSDT"):
        S, mid = SIG[sym]
        k = [x for x in S if not skip(x)]; s = [x for x in S if skip(x)]
        kept_all += k; skip_all += s
        for half, sel in (("first 30 days", lambda x: x["r"] < mid), ("last 30 days", lambda x: x["r"] >= mid)):
            kk = [x for x in k if sel(x)]; ss = [x for x in s if sel(x)]
            good = rate(kk) > rate(ss) and rate(kk) >= 0.52
            ok &= good
            print(f"    {sym} {half:13s} kept n={len(kk):4d} flipped {rate(kk):5.1%} | skipped n={len(ss):4d} "
                  f"flipped {rate(ss):5.1%}  {'ok' if good else 'NO'}")
        print(f"    {sym} all 60 days    kept {len(k)} ({len(k) / max(1, len(S)):.0%} of signals) flipped {rate(k):.1%}"
              f" ~${money(rate(k), FEE[sym]):+.2f}/trade | skipped {len(s)} flipped {rate(s):.1%}"
              f" ~${money(rate(s), FEE[sym]):+.2f}/trade | no filter ~${money(rate(S), FEE[sym]):+.2f}/trade")
    p1, p2, n1, n2 = rate(kept_all), rate(skip_all), len(kept_all), len(skip_all)
    pp = (p1 * n1 + p2 * n2) / (n1 + n2)
    z = (p1 - p2) / math.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2)) if n1 and n2 else 0
    ok &= z >= 2
    print(f"    both coins: kept {p1:.1%} vs skipped {p2:.1%}, difference z={z:+.1f}   "
          f"{'<== PASSES' if ok else 'does not pass'}")

# ============================ PART B
print("\n" + "=" * 30, "PART B: recorded Polymarket books, FLIP 5-15 s in at 40-60c")
R2 = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
RD = {}
for coin, rts, res, fs in R2.execute("select coin, round_ts, result, fee_schedule from rounds "
                                     "where tf='5m' and coin in ('btc','eth') and result in ('UP','DOWN')"):
    RD[(coin, rts)] = dict(res=res, rate=json.loads(fs).get("rate", 0.05) if fs else 0.05)
TOK = {(c, r, s): t for t, c, r, s in R2.execute("select tok, coin, round_ts, side from tokens where tf='5m' and coin in ('btc','eth')")}
WANT = set(TOK.values())
QT, QA = {}, {}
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


def ask(coin, r, side, ts):
    tok = TOK.get((coin, r, side))
    if tok not in QT:
        return None
    i = bisect.bisect_right(QT[tok], ts) - 1
    if i < 0 or ts - QT[tok][i] > 5:
        return None
    a = QA[tok][i]
    return a if a > 0 else None


rows = []
for sym, coin in (("BTCUSDT", "btc"), ("ETHUSDT", "eth")):
    for x in SIG[sym][0]:
        nr = x["r"] + 300
        if (coin, nr) not in RD:
            continue
        side = "UP" if x["dn"] else "DOWN"
        for ts in range(nr + 5, nr + 16):
            p = ask(coin, nr, side, ts)
            if p is not None and 0.40 <= p <= 0.60:
                n = 10 / p; won = side == RD[(coin, nr)]["res"]
                rows.append(dict(coin=coin, x=x, p=p, won=won,
                                 pnl=(n if won else 0) - 10 - RD[(coin, nr)]["rate"] * p * (1 - p) * n))
                break
for fname, skip in (("no filter", lambda x: False),) + FILTERS:
    for coin in ("btc", "eth", "both"):
        k = [r for r in rows if (coin == "both" or r["coin"] == coin) and not skip(r["x"])]
        s = [r for r in rows if (coin == "both" or r["coin"] == coin) and skip(r["x"])]
        f = lambda T: (f"n={len(T):3d} won {sum(r['won'] for r in T) / len(T):5.1%} ${sum(r['pnl'] for r in T) / len(T):+5.2f}/trade"
                       if T else "n=  0")
        print(f"  {fname:28s} {coin:4s} kept {f(k)}   skipped {f(s)}")
