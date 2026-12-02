"""User's request 2026-12-02: "make it profitable" - try other ideas instead of only the late 5-minute favourite.

PRE-REGISTERED 2026-12-02 ~20:15 UTC, before the first run. Research only; places no orders.

Data:  real_data/market_rec recorded order books (best bid/ask per token, kept at one point per second),
       BTC / ETH / SOL / XRP, 5-minute and 15-minute rounds, Nov 27 22:15 - Dec 2 UTC (gaps where the Mac
       slept). Official results from rounds.db. Day .db files are passed as arguments.
Trade: $10 at the side's best ask (whole $10 assumed to fill at that price), taker fee rate*p*(1-p) per
       share from each round's own fee schedule (BTC 0.05, ETH/SOL/XRP 0.01). Hold to the official result
       unless an exit rule says otherwise; a sale is at the best bid and pays the same fee.

E1  WHERE IS THE EDGE?  Grid of (time left in the round) x (price band). Entry = first second inside the
    time window where a side's ask is inside the band (if both sides qualify, the dearer one). One trade per
    round per cell. Per coin and timeframe, and all coins pooled.
E2  SELL EARLY AT A TARGET instead of holding: entries 5m 120-90 s left at 60-80c, and 15m 300-270 s and
    120-90 s left at 60-80c; sell all when the bid reaches 85 / 90 / 95c. Compared with holding, same trades.
E3  NEXT ROUND: does the next round repeat the last result? Official results: P(next = previous),
    P(next = previous | the previous round was a "turnaround": its favourite at 120 s left (ask >= 60c) lost).
    Tradable version: 10-30 s into the next round buy the previous winner (or the previous loser) at
    40-65c, hold. Also 60 days of Binance 1-minute candles as a long check of P(next = previous).

PASS RULE (decided now): a cell/rule passes only if
  - money per trade > 0 in the first 60% of the data (by time) AND in the last 40%, with >= 40 trades in
    the last 40%, AND
  - over all data, mean P&L per trade / its standard error >= 2.
Many cells are tested (about 250 in E1), so a few will pass by luck; any pass is a paper-test candidate,
not a proof. The 4 coins move together, so pooled coins are not independent trades.
"""
import bisect
import calendar
import collections
import json
import math
import os
import sqlite3
import statistics
import sys
import time
import urllib.request
from array import array
from datetime import datetime, timezone

STAKE = 10.0
R = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
ROUNDS = {}                       # (coin, tf, round_ts) -> dict
for coin, tf, rts, ets, res, fs, up, dn in R.execute(
        "select coin, tf, round_ts, end_ts, result, fee_schedule, up_token, down_token from rounds "
        "where tf in ('5m','15m') and result in ('UP','DOWN')"):
    rate = json.loads(fs).get("rate", 0.05) if fs else 0.05
    ROUNDS[(coin, tf, rts)] = dict(coin=coin, tf=tf, r=rts, end=ets, res=res, rate=rate)
TOK = {}                          # (coin, tf, round_ts, side) -> tok id used in the quotes table
for tok, coin, tf, rts, side in R.execute("select tok, coin, tf, round_ts, side from tokens where tf in ('5m','15m')"):
    TOK[(coin, tf, rts, side)] = tok
ONLY = os.environ.get("PM_COIN")              # PM_COIN=eth runs the test on one coin only
if ONLY:
    TOK = {k: v for k, v in TOK.items() if k[0] == ONLY}
WANT = set(TOK.values())

# ---- load quotes, one point per second per token (the last quote in that second)
QT, QB, QA = {}, {}, {}
t0 = time.time()
for f in sys.argv[1:]:
    uri = f"file:{f}?mode=ro" + ("" if f.startswith("real_data") else "&immutable=1")
    D = sqlite3.connect(uri, uri=True)
    last = {}
    for tok, ts, bid, ask in D.execute("select tok, ts_recv, bid, ask from quotes"):
        if tok in WANT:
            last[(tok, int(ts))] = (bid, ask)
    for (tok, s), (b, a) in last.items():
        if tok not in QT:
            QT[tok], QB[tok], QA[tok] = array("d"), array("d"), array("d")
        QT[tok].append(s); QB[tok].append(b if b is not None else -1); QA[tok].append(a if a is not None else -1)
    print(f"loaded {f.split('/')[-1]}  ({time.time() - t0:.0f} s)", file=sys.stderr)
for tok in QT:                                     # sort each token's points by time
    idx = sorted(range(len(QT[tok])), key=QT[tok].__getitem__)
    QT[tok] = array("d", (QT[tok][i] for i in idx)); QB[tok] = array("d", (QB[tok][i] for i in idx))
    QA[tok] = array("d", (QA[tok][i] for i in idx))


def quote(rd, side, ts, max_age=5):
    tok = TOK.get((rd["coin"], rd["tf"], rd["r"], side))
    if tok not in QT:
        return None
    T = QT[tok]
    i = bisect.bisect_right(T, ts) - 1
    if i < 0 or ts - T[i] > max_age:
        return None
    b, a = QB[tok][i], QA[tok][i]
    return (b if b > 0 else None, a if a > 0 else None)


def fee(rate, p, n):
    return rate * p * (1 - p) * n


def hold_pnl(rd, side, px):
    n = STAKE / px
    return (n if side == rd["res"] else 0.0) - STAKE - fee(rd["rate"], px, n)


def entry(rd, left_hi, left_lo, lo, hi):
    """First second with left_hi..left_lo seconds left where a side's ask is in [lo, hi]."""
    for ts in range(int(rd["end"] - left_hi), int(rd["end"] - left_lo) + 1):
        best = None
        for side in ("UP", "DOWN"):
            q = quote(rd, side, ts)
            if q and q[1] is not None and lo <= q[1] <= hi and (best is None or q[1] > best[1]):
                best = (side, q[1])
        if best:
            return ts, best[0], best[1]
    return None


ALL = sorted(ROUNDS.values(), key=lambda d: d["r"])
HAVE = [d for d in ALL if TOK.get((d["coin"], d["tf"], d["r"], "UP")) in QT]
SPLIT = HAVE[int(len(HAVE) * 0.6)]["r"] if HAVE else 0
print(f"{len(HAVE)} rounds with recorded books (of {len(ALL)}); split at "
      f"{datetime.fromtimestamp(SPLIT, timezone.utc):%m-%d %H:%M} UTC\n")


def stats(T):
    """T = list of (round_ts, pnl, px, rate, won)."""
    n = len(T)
    if not n:
        return None
    pn = [t[1] for t in T]
    m = sum(pn) / n
    se = statistics.pstdev(pn) / math.sqrt(n) if n > 1 else 1e9
    a = [t[1] for t in T if t[0] < SPLIT]; b = [t[1] for t in T if t[0] >= SPLIT]
    w = sum(t[4] for t in T) / n
    be = sum(t[2] + t[3] * t[2] * (1 - t[2]) for t in T) / n
    ok = (len(b) >= 40 and a and sum(a) > 0 and sum(b) > 0 and se > 0 and m / se >= 2)
    return dict(n=n, m=m, t=m / se if se else 0, tot=sum(pn), w=w, be=be,
                a=sum(a) / len(a) if a else 0, b=sum(b) / len(b) if b else 0, nb=len(b), ok=ok)


def fmt(name, s):
    if not s:
        return
    print(f"  {name:34s} n={s['n']:4d} won {s['w']:5.1%} need {s['be']:5.1%} edge {s['w'] - s['be']:+5.1%}  "
          f"${s['m']:+5.2f}/trade (t={s['t']:+4.1f})  first60% ${s['a']:+5.2f}  last40% ${s['b']:+5.2f} "
          f"(n={s['nb']}){'   <== PASSES' if s['ok'] else ''}")


# ===================== E1
WIN = {"5m": [(285, 255), (240, 210), (180, 150), (120, 90), (60, 45), (30, 20), (15, 8)],
       "15m": [(840, 810), (600, 570), (420, 390), (300, 270), (180, 150), (120, 90), (60, 45), (30, 20), (15, 8)]}
BANDS = [(0.05, 0.199), (0.20, 0.399), (0.40, 0.599), (0.60, 0.699), (0.70, 0.799), (0.80, 0.899), (0.90, 0.97)]
COINS = ("btc", "eth", "sol", "xrp")
print("=" * 30, "E1  where is the edge (pooled coins; per-coin lines only for passing or n>=60 & |t|>=2)")
passes = []
ncell = 0
for tf in ("5m", "15m"):
    for (h, l) in WIN[tf]:
        print(f"\n{tf}  {h}-{l} s left")
        for lo, hi in BANDS:
            per = {c: [] for c in COINS}
            for rd in HAVE:
                if rd["tf"] != tf:
                    continue
                e = entry(rd, h, l, lo, hi)
                if e:
                    _, side, px = e
                    per[rd["coin"]].append((rd["r"], hold_pnl(rd, side, px), px, rd["rate"], side == rd["res"]))
            pooled = sum(per.values(), [])
            s = stats(pooled); ncell += 1
            fmt(f"{lo * 100:.0f}-{hi * 100:.0f}c all coins", s)
            if s and s["ok"]:
                passes.append((tf, h, l, lo, hi, "all", s))
            for c in COINS:
                sc = stats(per[c]); ncell += 1
                if sc and (sc["ok"] or (sc["n"] >= 60 and abs(sc["t"]) >= 2)):
                    fmt(f"    {c}", sc)
                    if sc["ok"]:
                        passes.append((tf, h, l, lo, hi, c, sc))
print(f"\nE1: {ncell} cells tested, {len(passes)} pass; about {ncell * 0.025:.0f} would pass by luck alone")

# ===================== E2
print("\n" + "=" * 30, "E2  sell early at a target vs hold (pooled coins and BTC only)")
for tf, h, l in (("5m", 120, 90), ("15m", 300, 270), ("15m", 120, 90)):
    for who in ("all", "btc"):
        res = collections.defaultdict(list)
        for rd in HAVE:
            if rd["tf"] != tf or (who != "all" and rd["coin"] != who):
                continue
            e = entry(rd, h, l, 0.60, 0.80)
            if not e:
                continue
            ts0, side, px = e
            n = STAKE / px
            base = (rd["r"], hold_pnl(rd, side, px), px, rd["rate"], side == rd["res"])
            res["hold"].append(base)
            for tgt in (0.85, 0.90, 0.95):
                sold = None
                for ts in range(ts0 + 1, int(rd["end"])):
                    q = quote(rd, side, ts)
                    if q and q[0] is not None and q[0] >= tgt:
                        sold = q[0]; break
                if sold is None:
                    res[f"sell at {tgt * 100:.0f}c"].append(base)
                else:
                    pnl = n * sold - fee(rd["rate"], sold, n) - STAKE - fee(rd["rate"], px, n)
                    res[f"sell at {tgt * 100:.0f}c"].append((rd["r"], pnl, px, rd["rate"], pnl > 0))
        print(f"\n{tf} entry {h}-{l} s left at 60-80c, {who}:")
        for k in ("hold", "sell at 85c", "sell at 90c", "sell at 95c"):
            fmt(k, stats(res[k]))

# ===================== E3
print("\n" + "=" * 30, "E3  does the next round repeat the last one?")
for tf in ("5m", "15m"):
    for c in COINS:
        seq = sorted((d for d in ALL if d["tf"] == tf and d["coin"] == c), key=lambda d: d["r"])
        step = 300 if tf == "5m" else 900
        pairs = [(a, b) for a, b in zip(seq, seq[1:]) if b["r"] - a["r"] == step]
        same = sum(a["res"] == b["res"] for a, b in pairs)
        turn = []
        for a, b in pairs:
            fav = None
            for side in ("UP", "DOWN"):
                q = quote(a, side, a["end"] - 120)
                if q and q[1] is not None and q[1] >= 0.60:
                    fav = side
            if fav and fav != a["res"]:
                turn.append(a["res"] == b["res"])
        print(f"  {tf} {c}: next = previous {same}/{len(pairs)} = {same / max(1, len(pairs)):.1%};  after a turnaround "
              f"round: next = its winner {sum(turn)}/{len(turn)} = {sum(turn) / max(1, len(turn)):.1%}")
print("\n  tradable: 10-30 s into the round, buy the previous winner / previous loser at 40-65c, hold")
for tf in ("5m", "15m"):
    step = 300 if tf == "5m" else 900
    for pick in ("previous winner", "previous loser", "winner after turnaround", "loser after turnaround"):
        T = []
        for c in COINS:
            seq = sorted((d for d in HAVE if d["tf"] == tf and d["coin"] == c), key=lambda d: d["r"])
            for a, b in zip(seq, seq[1:]):
                if b["r"] - a["r"] != step:
                    continue
                if "turnaround" in pick:
                    fav = None
                    for side in ("UP", "DOWN"):
                        q = quote(a, side, a["end"] - 120)
                        if q and q[1] is not None and q[1] >= 0.60:
                            fav = side
                    if not fav or fav == a["res"]:
                        continue
                want = a["res"] if "winner" in pick else ("DOWN" if a["res"] == "UP" else "UP")
                for ts in range(b["r"] + 10, b["r"] + 31):
                    q = quote(b, want, ts)
                    if q and q[1] is not None and 0.40 <= q[1] <= 0.65:
                        T.append((b["r"], hold_pnl(b, want, q[1]), q[1], b["rate"], want == b["res"])); break
        fmt(f"{tf} {pick}", stats(T))


def binance_repeat(sym, minutes, days=60):
    end = int(time.time()) // 60 * 60; start = end - days * 86400
    K = {}; t = start
    while t < end:
        u = f"https://api.binance.com/api/v3/klines?symbol={sym}&interval=1m&startTime={t * 1000}&limit=1000"
        r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "research"}), timeout=20))
        if not r:
            break
        for x in r:
            K[int(x[0]) // 1000] = (float(x[1]), float(x[4]))
        t = int(r[-1][0]) // 1000 + 60
    out = {}
    for m in minutes:
        dirs = []
        s = (start // (m * 60) + 1) * m * 60
        for r0 in range(s, end - m * 60, m * 60):
            if r0 in K and r0 + (m - 1) * 60 in K:
                dirs.append(K[r0 + (m - 1) * 60][1] >= K[r0][0])
        same = sum(a == b for a, b in zip(dirs, dirs[1:]))
        rr = [c for a, b, c in zip(dirs, dirs[1:], dirs[2:]) if a == b]
        out[m] = (same, len(dirs) - 1, sum(x == rr_prev for x, rr_prev in zip(rr, [True] * len(rr))))
        two = [(a, b, c) for a, b, c in zip(dirs, dirs[1:], dirs[2:]) if a == b]
        out[m] = (same, len(dirs) - 1, sum(c == b for a, b, c in two), len(two))
    return out


print("\n  60 days of Binance 1-minute candles (BTC), round = clock-aligned window:")
try:
    for m, (s, n, s2, n2) in binance_repeat("BTCUSDT", (5, 15)).items():
        print(f"    {m:2d}m: next = previous {s}/{n} = {s / n:.1%};  after 2 the same, a 3rd the same {s2}/{n2} = {s2 / n2:.1%}")
except Exception as ex:
    print("    Binance not reachable:", ex)

# ===================== the current late rule (5m, 120-90 s left, 60-80c) by 6-hour block and by day
print("\n" + "=" * 30, "current late rule (5m, 120-90 s left, 60-80c) by time of day and by day")
cur = []
for rd in HAVE:
    if rd["tf"] == "5m":
        e = entry(rd, 120, 90, 0.60, 0.80)
        if e:
            cur.append((rd, hold_pnl(rd, e[1], e[2]), e[2], e[1] == rd["res"]))
for a in (0, 6, 12, 18):
    fmt(f"{a:02d}-{a + 6:02d} UTC", stats([(rd["r"], p, px, rd["rate"], w) for rd, p, px, w in cur
                                           if a <= datetime.fromtimestamp(rd["r"], timezone.utc).hour < a + 6]))
for d in sorted({datetime.fromtimestamp(rd["r"], timezone.utc).strftime("%m-%d") for rd, *_ in cur}):
    fmt(f"day {d}", stats([(rd["r"], p, px, rd["rate"], w) for rd, p, px, w in cur
                           if datetime.fromtimestamp(rd["r"], timezone.utc).strftime("%m-%d") == d]))
