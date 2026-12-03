"""User's question 2026-12-03 ~10:00 UTC: why is BTC-FLIP losing, what is not working, what should we care about?

Live so far (online, Dec 3 00:25-09:45 UTC, collected from the saved state snapshots): 22 BTC trades, 8 won (36%),
-$69. 16 of the 22 bought UP during BTC's fall from about 59k to 54k, often in back-to-back rounds of one long
DOWN streak (the bot counts a streak only up to 4, so it bets again every round while the streak lasts).

PRE-REGISTERED 2026-12-03 ~10:05 UTC, before the first run. Research only; places no orders.
PART A - 61 days of Binance 1-minute candles, BTCUSDT and ETHUSDT (as research/pm_flip_trend_test.py).
  P(next round flips) after a FLIP signal, split by:
    A1 streak length of the signal round: 1-3 (big move only), 4, 5, 6, 7, 8+
       (a bet at streak 5 is the bot's 2nd bet in the same streak after the 1st lost, 6 the 3rd, ...)
    A2 size of the signal round vs the 12 before it: under 2.5x (streak only), 2.5-3.5x, 3.5-5x, over 5x
    A3 side FLIP buys: UP (after a DOWN signal) or DOWN
    A4 24-hour move before the signal, signed with the signal round (+ = same way): under -3%, -3..-1%, -1..+1%,
       +1..+3%, over +3%
    A5 6-hour block of the day (UTC)
  and the rule "at most N bets per streak" (skip streak > 3 + N for streak signals that are not big): N = 1, 2.
  Money estimate: $10 at 50c, taker fee rate*p*(1-p) (BTC 0.05, ETH 0.01), held to the result.
PART B - recorded Polymarket books (Nov 28 - Dec 3), FLIP bought 5-15 s in at 40-60c as the bot:
  win rate vs the price paid (does the market already price the bounce?), by price band and by A1.
A change to the bot would need: a group that is worse than the rest on BOTH coins, in BOTH 30-day halves, with
z >= 2 for the difference on both coins pooled. Nothing is changed by this script.
Usage: python3 research/pm_flip_why_test.py <recorded day .db files ...>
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
from datetime import datetime, timezone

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
            K[int(x[0]) // 1000] = (float(x[1]), float(x[4]))
        t = int(r[-1][0]) // 1000 + 60
    return K, start, end


def signals(sym):
    K, start, end = candles(sym)
    R = []
    s = (start // 300 + 1) * 300
    for r in range(s, end - 300, 300):
        m = [K.get(r + 60 * i) for i in range(5)]
        R.append(None if None in m else dict(r=r, o=m[0][0], c=m[4][1], up=m[4][1] >= m[0][0],
                                             move=abs(m[4][1] - m[0][0])))
    out = []
    run = 0
    for i, a in enumerate(R):
        if not a:
            run = 0; continue
        run = run + 1 if i and R[i - 1] and R[i - 1]["up"] == a["up"] else 1
        if i < 289 or i + 1 >= len(R) or not R[i + 1] or not R[i - 288]:
            continue
        prev12 = [x["move"] for x in R[i - 12:i] if x]
        ratio = a["move"] / (statistics.median(prev12) or 1e-9) if len(prev12) >= 8 else 0
        if not (ratio > 2.5 or run >= 4):
            continue
        d = 1 if a["up"] else -1
        out.append(dict(r=a["r"], flip=R[i + 1]["up"] != a["up"], buy="DOWN" if a["up"] else "UP", run=run,
                        ratio=ratio, big=ratio > 2.5, day=(R[i - 1]["c"] / R[i - 288]["c"] - 1) * 100 * d,
                        hour=datetime.fromtimestamp(a["r"] + 300, timezone.utc).hour))
    return out, (start + end) // 2


def rate(xs):
    return (sum(x["flip"] for x in xs) / len(xs)) if xs else float("nan")


FEE = {"BTCUSDT": 0.05, "ETHUSDT": 0.01}


def money(xs, fee):
    return (rate(xs) * 20 - 10 - fee * 5) if xs else float("nan")


def line(name, xs, mid, fee):
    a = [x for x in xs if x["r"] < mid]; b = [x for x in xs if x["r"] >= mid]
    print(f"    {name:26s} n={len(xs):5d} flipped {rate(xs):5.1%} (~${money(xs, fee):+5.2f}/trade)  "
          f"first 30 days {rate(a):5.1%}  last 30 days {rate(b):5.1%}")


GROUPS = {
    "A1 streak length": [("1-3 (big move only)", lambda x: x["run"] <= 3), ("4", lambda x: x["run"] == 4),
                         ("5", lambda x: x["run"] == 5), ("6", lambda x: x["run"] == 6), ("7", lambda x: x["run"] == 7),
                         ("8+", lambda x: x["run"] >= 8)],
    "A2 size vs the last hour": [("under 2.5x (streak only)", lambda x: x["ratio"] <= 2.5),
                                 ("2.5-3.5x", lambda x: 2.5 < x["ratio"] <= 3.5),
                                 ("3.5-5x", lambda x: 3.5 < x["ratio"] <= 5), ("over 5x", lambda x: x["ratio"] > 5)],
    "A3 side bought": [("UP (after DOWN)", lambda x: x["buy"] == "UP"), ("DOWN (after UP)", lambda x: x["buy"] == "DOWN")],
    "A4 24 h move (+ = same way)": [("under -3%", lambda x: x["day"] < -3), ("-3..-1%", lambda x: -3 <= x["day"] < -1),
                                    ("-1..+1%", lambda x: -1 <= x["day"] <= 1), ("+1..+3%", lambda x: 1 < x["day"] <= 3),
                                    ("over +3%", lambda x: x["day"] > 3)],
    "A5 block (UTC)": [(f"{h:02d}-{h + 6:02d}", (lambda h: lambda x: h <= x["hour"] < h + 6)(h)) for h in (0, 6, 12, 18)],
}

print("=" * 30, "PART A: 60 days of Binance candles")
SIG = {}
for sym in ("BTCUSDT", "ETHUSDT"):
    S, mid = signals(sym)
    SIG[sym] = (S, mid)
    print(f"\n### {sym}: {len(S)} FLIP signals")
    line("all signals", S, mid, FEE[sym])
    for g, items in GROUPS.items():
        print(f"  {g}:")
        for nm, f in items:
            line(nm, [x for x in S if f(x)], mid, FEE[sym])
    print("  bets per streak cap (streak signals that are not big moves):")
    for N in (1, 2):
        keep = [x for x in S if x["big"] or x["run"] <= 3 + N]
        line(f"at most {N} per streak", keep, mid, FEE[sym])
        line(f"  (skipped by it)", [x for x in S if not (x["big"] or x["run"] <= 3 + N)], mid, FEE[sym])

print("\n--- groups worse than the rest on both coins, both halves (z of pooled difference)")
for g, items in GROUPS.items():
    for nm, f in items:
        good = True; zin, zout = [], []
        for sym in ("BTCUSDT", "ETHUSDT"):
            S, mid = SIG[sym]
            for half in (lambda x: x["r"] < mid, lambda x: x["r"] >= mid):
                i = [x for x in S if half(x) and f(x)]; o = [x for x in S if half(x) and not f(x)]
                good &= bool(i) and rate(i) < rate(o)
            zin += [x for x in S if f(x)]; zout += [x for x in S if not f(x)]
        if good and zin and zout:
            p1, p2, n1, n2 = rate(zin), rate(zout), len(zin), len(zout)
            pp = (p1 * n1 + p2 * n2) / (n1 + n2)
            z = (p2 - p1) / math.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2))
            print(f"  {g} / {nm}: flipped {p1:.1%} vs rest {p2:.1%}, z={z:+.1f}"
                  f"{'  <== real (z >= 2)' if z >= 2 else '  (not proven)'}")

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
        for ts in range(nr + 5, nr + 16):
            p = ask(coin, nr, x["buy"], ts)
            if p is not None and 0.40 <= p <= 0.60:
                n = 10 / p; won = x["buy"] == RD[(coin, nr)]["res"]
                rows.append(dict(coin=coin, x=x, p=p, won=won,
                                 pnl=(n if won else 0) - 10 - RD[(coin, nr)]["rate"] * p * (1 - p) * n))
                break


def bline(name, T):
    if not T:
        return
    w = sum(r["won"] for r in T) / len(T); pr = sum(r["p"] for r in T) / len(T)
    pn = [r["pnl"] for r in T]; m = sum(pn) / len(T)
    se = statistics.pstdev(pn) / math.sqrt(len(T)) if len(T) > 1 else float("inf")
    print(f"    {name:26s} n={len(T):3d} won {w:5.1%} paid {pr * 100:4.1f}c  edge {(w - pr) * 100:+5.1f} pts  "
          f"${m:+5.2f}/trade (t={m / se:+4.1f})")


for coin in ("btc", "eth"):
    C = [r for r in rows if r["coin"] == coin]
    print(f"\n  {coin.upper()}")
    bline("all", C)
    for nm, lo, hi in (("paid 40-45c", .40, .45), ("paid 45-50c", .45, .50), ("paid 50-55c", .50, .55),
                       ("paid 55-60c", .55, .601)):
        bline(nm, [r for r in C if lo <= r["p"] < hi])
    for nm, f in GROUPS["A1 streak length"]:
        bline("streak " + nm, [r for r in C if f(r["x"])])
    for nm, f in GROUPS["A3 side bought"]:
        bline("bought " + nm, [r for r in C if f(r["x"])])
