"""User's idea 2026-12-02: use the CURRENT 5-minute round to predict the NEXT one.

PRE-REGISTERED 2026-12-02 ~20:25 UTC, before the first run. Research only; places no orders.
Earlier result (research/pm_ideas_grid_test.py, E3): on 60 days of BTC the next 5-minute round goes the same way
only 48.5% of the time, but buying the previous loser 10-30 s into the next round made only +0.9% (not proven),
because Polymarket already prices it. This test looks deeper.

PART A - patterns, 60 days of Binance 1-minute candles, BTCUSDT and ETHUSDT, clock-aligned 5-minute rounds
(direction = UP if the round's last close >= its first open; Polymarket settles on Chainlink, so this is a proxy).
P(next round goes the SAME way as the current one), split by:
  A1 size of the current round's move vs the median size over the previous 12 rounds (5 groups)
  A2 how the current round closed inside its own range: strong close (top/bottom 20% in its direction) or not
  A3 turnaround: the current round's direction at minute 3 differs from its final direction
  A4 streak: the current round is the 1st, 2nd, 3rd, 4th+ in a row the same way
  A5 6-hour block of the day (UTC)
A group counts as a pattern only if it differs from 50% by z >= 3 over all 60 days AND goes the same way in both
30-day halves AND on both coins.
PART B - can it be bought? Recorded Polymarket books (real_data/market_rec, BTC and ETH 5-minute rounds,
Nov 27 - Dec 2). The current round's leader at 30 s before its close (the side whose ask is >= 50c) stands in for
its direction. Buy $10 of the NEXT round:
  B1 FLIP  the side opposite to that leader, at its ask 30 s BEFORE the next round opens (pre-open book)
  B2 FLIP  the same, 5-15 s after it opens
  B3 SAME  the leader's side, at the same two moments (comparison)
  only if the ask is 40-60c; taker fee rate*p*(1-p) per share (BTC 0.05, ETH 0.01); held to the official result.
  Also each Part A pattern that passes, applied as a filter on B1/B2.
PASS RULE for Part B (as the other tests): money per trade > 0 in the first 60% and the last 40% (>= 40 trades)
and mean / standard error >= 2.
"""
import bisect
import json
import math
import sqlite3
import statistics
import sys
import time
import urllib.request
from array import array
from datetime import datetime, timezone


def candles(sym, days=60):
    end = int(time.time()) // 60 * 60; start = end - days * 86400
    K = {}; t = start
    while t < end:
        u = f"https://api.binance.com/api/v3/klines?symbol={sym}&interval=1m&startTime={t * 1000}&limit=1000"
        r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "research"}), timeout=20))
        if not r:
            break
        for x in r:
            K[int(x[0]) // 1000] = (float(x[1]), float(x[2]), float(x[3]), float(x[4]))   # o h l c
        t = int(r[-1][0]) // 1000 + 60
    return K, start, end


def rounds_from(K, start, end):
    out = []
    s = (start // 300 + 1) * 300
    for r in range(s, end - 300, 300):
        m = [K.get(r + 60 * i) for i in range(5)]
        if None in m:
            out.append(None); continue
        o = m[0][0]; c = m[4][3]; hi = max(x[1] for x in m); lo = min(x[2] for x in m)
        c3 = m[2][3]
        out.append(dict(r=r, up=c >= o, move=abs(c - o), pos=(c - lo) / (hi - lo) if hi > lo else 0.5,
                        turn=(c3 >= o) != (c >= o)))
    return out


def zline(name, xs, mid_ts):
    n = len(xs)
    if n < 50:
        return None
    p = sum(x[1] for x in xs) / n
    z = (p - 0.5) / math.sqrt(0.25 / n)
    a = [x[1] for x in xs if x[0] < mid_ts]; b = [x[1] for x in xs if x[0] >= mid_ts]
    pa = sum(a) / len(a) if a else 0.5; pb = sum(b) / len(b) if b else 0.5
    print(f"    {name:34s} n={n:5d}  next same way {p:5.1%}  (z={z:+5.1f})  first 30 days {pa:5.1%}  last 30 days {pb:5.1%}")
    return dict(p=p, z=z, pa=pa, pb=pb)


def part_a(sym):
    K, start, end = candles(sym)
    R = rounds_from(K, start, end)
    mid = (start + end) // 2
    groups = {}
    print(f"\n### {sym}: {sum(1 for x in R if x)} rounds")
    feat = FEAT.setdefault(sym, {})
    pairs = [(a, b, R[max(0, i - 12):i]) for i, (a, b) in enumerate(zip(R, R[1:])) if a and b]
    groups["all"] = [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs]
    print("  overall:"); res = {"all": zline("all rounds", groups["all"], mid)}
    print("  A1 size of the current move vs the last hour's median:")
    for lo, hi, nm in ((0, 0.5, "under 0.5x"), (0.5, 1, "0.5-1x"), (1, 1.5, "1-1.5x"), (1.5, 2.5, "1.5-2.5x"), (2.5, 99, "over 2.5x")):
        xs = []
        for a, b, prev in pairs:
            pm = [x["move"] for x in prev if x]
            if len(pm) >= 8:
                k = a["move"] / (statistics.median(pm) or 1e-9)
                if lo <= k < hi:
                    xs.append((a["r"], a["up"] == b["up"]))
        res["A1 " + nm] = zline(nm, xs, mid)
    print("  A2 close inside its own range:")
    strong = lambda a: (a["pos"] >= 0.8) if a["up"] else (a["pos"] <= 0.2)
    res["A2 strong"] = zline("strong close (top/bottom 20%)", [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs if strong(a)], mid)
    res["A2 weak"] = zline("not a strong close", [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs if not strong(a)], mid)
    print("  A3 turnaround (minute-3 direction lost):")
    res["A3 turn"] = zline("turnaround round", [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs if a["turn"]], mid)
    res["A3 noturn"] = zline("no turnaround", [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs if not a["turn"]], mid)
    print("  A4 streak length of the current round:")
    streak = {}
    run = 0
    for i, a in enumerate(R):
        if not a:
            run = 0; continue
        run = run + 1 if i and R[i - 1] and R[i - 1]["up"] == a["up"] else 1
        streak[a["r"]] = run
    for i, a in enumerate(R):
        if a:
            pm = [x["move"] for x in R[max(0, i - 12):i] if x]
            feat[a["r"]] = dict(ratio=a["move"] / (statistics.median(pm) or 1e-9) if len(pm) >= 8 else None,
                                streak=streak.get(a["r"], 0))
    for k, nm in ((1, "1st"), (2, "2nd in a row"), (3, "3rd in a row"), (4, "4th+ in a row")):
        res[f"A4 {nm}"] = zline(nm, [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs
                                     if (streak.get(a["r"], 0) >= 4 if k == 4 else streak.get(a["r"], 0) == k)], mid)
    print("  A5 time of day (UTC):")
    for h in (0, 6, 12, 18):
        res[f"A5 {h:02d}"] = zline(f"{h:02d}-{h + 6:02d}", [(a["r"], a["up"] == b["up"]) for a, b, _ in pairs
                                                          if h <= datetime.fromtimestamp(a["r"], timezone.utc).hour < h + 6], mid)
    return res


FEAT = {}                                         # sym -> round start -> {ratio, streak}
print("=" * 30, "PART A: patterns on 60 days of Binance candles")
A = {sym: part_a(sym) for sym in ("BTCUSDT", "ETHUSDT")}
passing = []
for k in A["BTCUSDT"]:
    a, b = A["BTCUSDT"].get(k), A["ETHUSDT"].get(k)
    if a and b and abs(a["z"]) >= 3 and abs(b["z"]) >= 3 and \
            all((x - 0.5) * (a["p"] - 0.5) > 0 for x in (a["pa"], a["pb"], b["p"], b["pa"], b["pb"])):
        passing.append(k)
print("\nPatterns that pass (z >= 3 on both coins, same way in both halves):", passing or "none")

# ============================ PART B
print("\n" + "=" * 30, "PART B: can it be bought on Polymarket? (recorded books)")
R2 = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
RD = {}
for coin, rts, ets, res, fs in R2.execute("select coin, round_ts, end_ts, result, fee_schedule from rounds "
                                          "where tf='5m' and coin in ('btc','eth') and result in ('UP','DOWN')"):
    RD[(coin, rts)] = dict(coin=coin, r=rts, end=ets, res=res, rate=json.loads(fs).get("rate", 0.05) if fs else 0.05)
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


opp = {"UP": "DOWN", "DOWN": "UP"}
rows = []
for (coin, r), cur in sorted(RD.items(), key=lambda kv: kv[0][1]):
    nxt = RD.get((coin, r + 300))
    if not nxt:
        continue
    au, ad = ask(coin, r, "UP", cur["end"] - 30), ask(coin, r, "DOWN", cur["end"] - 30)
    if au is None or ad is None:
        continue
    leader = "UP" if au >= ad else "DOWN"
    for when, t0, t1 in (("pre-open 30 s", nxt["r"] - 30, nxt["r"] - 30), ("5-15 s in", nxt["r"] + 5, nxt["r"] + 15)):
        for pick, side in (("FLIP", opp[leader]), ("SAME", leader)):
            for ts in range(t0, t1 + 1):
                p = ask(coin, nxt["r"], side, ts)
                if p is not None and 0.40 <= p <= 0.60:
                    n = 10 / p; won = side == nxt["res"]
                    f = FEAT.get("BTCUSDT" if coin == "btc" else "ETHUSDT", {}).get(r, {})
                    rows.append(dict(coin=coin, r=nxt["r"], when=when, pick=pick, p=p, won=won,
                                     big=(f.get("ratio") or 0) > 2.5, streak4=f.get("streak", 0) >= 4,
                                     pnl=(n if won else 0) - 10 - nxt["rate"] * p * (1 - p) * n))
                    break
if rows:
    rs = sorted({x["r"] for x in rows}); SPLIT = rs[int(len(rs) * 0.6)]
    for filt, keep in (("all rounds", lambda x: True), ("after a BIG move (A1 over 2.5x)", lambda x: x["big"]),
                       ("after a 4+ STREAK (A4)", lambda x: x["streak4"]),
                       ("after a big move OR a 4+ streak", lambda x: x["big"] or x["streak4"])):
      print(f"\n  --- {filt}")
      for coin in ("btc", "eth", "both"):
        for when in ("pre-open 30 s", "5-15 s in"):
            for pick in ("FLIP", "SAME"):
                T = [x for x in rows if (coin == "both" or x["coin"] == coin) and x["when"] == when and x["pick"] == pick
                     and keep(x)]
                if not T:
                    continue
                pn = [x["pnl"] for x in T]; m = sum(pn) / len(T)
                se = statistics.pstdev(pn) / math.sqrt(len(T)) if len(T) > 1 else 1e9
                a = [x["pnl"] for x in T if x["r"] < SPLIT]; b = [x["pnl"] for x in T if x["r"] >= SPLIT]
                ok = len(b) >= 40 and a and sum(a) > 0 and sum(b) > 0 and m / se >= 2
                print(f"  {coin:4s} {when:14s} {pick}  n={len(T):4d} won {sum(x['won'] for x in T) / len(T):5.1%} "
                      f"avg price {sum(x['p'] for x in T) / len(T) * 100:4.1f}c  ${m:+5.2f}/trade (t={m / se:+4.1f})  "
                      f"first60% ${sum(a) / max(1, len(a)):+5.2f} last40% ${sum(b) / max(1, len(b)):+5.2f} (n={len(b)})"
                      f"{'  <== PASSES' if ok else ''}")
else:
    print("  no recorded next-round prices")
