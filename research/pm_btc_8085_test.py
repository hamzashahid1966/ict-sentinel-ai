"""User's question 2026-12-02: move the BTC late rule from 60-80c to 80-85c?

PRE-REGISTERED 2026-12-02 ~21:30 UTC, before the first run. Research only; places no orders.
Data:  real_data/market_rec recorded books (best bid/ask, one point a second), BTC 5-minute rounds,
       Nov 27 - Dec 2 2026; official results from rounds.db. Day .db files as arguments.
Trade: first second inside the time window where a side's ask is inside the band; $10 at that ask, taker fee
       0.05*p*(1-p) per share; held to the official result. One trade per round per line.
Lines: bands 80-85c (the question), 85-90c, 80-90c, and 60-80c (today's rule) for comparison;
       windows 120-90 s left (today's), 180-150, 60-45 and 30-20 s left.
       The 80-85c / 120-90 s line is also split by 6-hour block, by day, and 00-12 vs 12-24 UTC.
Break-even at 82c is about 82.7% wins: a win pays about $2.10 after the fee, a loss costs $10.09.
PASS RULE (as the other tests): money per trade > 0 in the first 60% (by time) AND the last 40% (>= 40 trades),
and mean / standard error >= 2 over all data.
"""
import bisect
import json
import math
import sqlite3
import statistics
import sys
from array import array
from datetime import datetime, timezone

STAKE = 10.0
R = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
ROUNDS = [dict(r=r, end=e, res=res, rate=json.loads(fs).get("rate", 0.05) if fs else 0.05)
          for r, e, res, fs in R.execute("select round_ts, end_ts, result, fee_schedule from rounds "
                                          "where coin='btc' and tf='5m' and result in ('UP','DOWN')")]
TOK = {(r, s): t for t, r, s in R.execute("select tok, round_ts, side from tokens where coin='btc' and tf='5m'")}
WANT = set(TOK.values())
QT, QB, QA = {}, {}, {}
for f in sys.argv[1:]:
    D = sqlite3.connect(f"file:{f}?mode=ro" + ("" if f.startswith("real_data") else "&immutable=1"), uri=True)
    last = {}
    for tok, ts, bid, ask in D.execute("select tok, ts_recv, bid, ask from quotes"):
        if tok in WANT:
            last[(tok, int(ts))] = (bid, ask)
    for (tok, s), (b, a) in sorted(last.items(), key=lambda kv: kv[0][1]):
        if tok not in QT:
            QT[tok], QB[tok], QA[tok] = array("d"), array("d"), array("d")
        QT[tok].append(s); QB[tok].append(b if b is not None else -1); QA[tok].append(a if a is not None else -1)


def ask(r, side, ts):
    tok = TOK.get((r, side))
    if tok not in QT:
        return None
    i = bisect.bisect_right(QT[tok], ts) - 1
    if i < 0 or ts - QT[tok][i] > 5:
        return None
    a = QA[tok][i]
    return a if a > 0 else None


HAVE = sorted((d for d in ROUNDS if TOK.get((d["r"], "UP")) in QT), key=lambda d: d["r"])
SPLIT = HAVE[int(len(HAVE) * 0.6)]["r"]
print(f"{len(HAVE)} BTC 5-minute rounds with books; split at {datetime.fromtimestamp(SPLIT, timezone.utc):%m-%d %H:%M} UTC\n")


def trades(hi_left, lo_left, lo, hi):
    out = []
    for d in HAVE:
        for ts in range(d["end"] - hi_left, d["end"] - lo_left + 1):
            hit = None
            for side in ("UP", "DOWN"):
                a = ask(d["r"], side, ts)
                if a is not None and lo <= a <= hi and (hit is None or a > hit[1]):
                    hit = (side, a)
            if hit:
                side, p = hit
                n = STAKE / p
                won = side == d["res"]
                out.append(dict(r=d["r"], p=p, won=won, pnl=(n if won else 0) - STAKE - d["rate"] * p * (1 - p) * n))
                break
    return out


def line(name, T):
    if not T:
        print(f"  {name:28s} no trades"); return
    n = len(T); pn = [t["pnl"] for t in T]; m = sum(pn) / n
    se = statistics.pstdev(pn) / math.sqrt(n) if n > 1 else 1e9
    w = sum(t["won"] for t in T) / n; be = sum(t["p"] + 0.05 * t["p"] * (1 - t["p"]) for t in T) / n
    a = [t["pnl"] for t in T if t["r"] < SPLIT]; b = [t["pnl"] for t in T if t["r"] >= SPLIT]
    eq = pk = dd = 0.0; streak = worst = 0
    for t in T:
        eq += t["pnl"]; pk = max(pk, eq); dd = min(dd, eq - pk)
        streak = 0 if t["won"] else streak + 1; worst = max(worst, streak)
    ok = len(b) >= 40 and a and sum(a) > 0 and sum(b) > 0 and se > 0 and m / se >= 2
    print(f"  {name:28s} n={n:3d} won {w:5.1%} need {be:5.1%} edge {w - be:+5.1%}  ${m:+5.2f}/trade (t={m / se:+4.1f}) "
          f"total ${sum(pn):+7.2f}  first60% ${sum(a) / max(1, len(a)):+5.2f} last40% ${sum(b) / max(1, len(b)):+5.2f} "
          f"(n={len(b)})  worst drop ${dd:.0f}, longest losing run {worst}{'  <== PASSES' if ok else ''}")


for h, l in ((120, 90), (180, 150), (60, 45), (30, 20)):
    print(f"{h}-{l} s left:")
    for lo, hi, nm in ((0.80, 0.85, "80-85c"), (0.85, 0.90, "85-90c"), (0.80, 0.90, "80-90c"), (0.60, 0.80, "60-80c (today's rule)")):
        line(nm, trades(h, l, lo, hi))
    print()
T = trades(120, 90, 0.80, 0.85)
hour = lambda t: datetime.fromtimestamp(t["r"], timezone.utc).hour
print("80-85c, 120-90 s left, by time of day (UTC):")
for a in (0, 6, 12, 18):
    line(f"{a:02d}-{a + 6:02d}", [t for t in T if a <= hour(t) < a + 6])
line("00-12", [t for t in T if hour(t) < 12])
line("12-24", [t for t in T if hour(t) >= 12])
print("\n80-85c, 120-90 s left, by day:")
for d in sorted({datetime.fromtimestamp(t["r"], timezone.utc).strftime("%m-%d") for t in T}):
    line(d, [t for t in T if datetime.fromtimestamp(t["r"], timezone.utc).strftime("%m-%d") == d])
