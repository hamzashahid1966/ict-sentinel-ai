"""User's idea 2026-12-02: on 15-minute rounds do NOT wait for the end; enter early from what the market shows,
and sell the moment the trade is +50% in profit.

PRE-REGISTERED 2026-12-02 ~20:55 UTC, before the first run. Research only; places no orders.
Data:  real_data/market_rec recorded books (best bid/ask, one point a second), BTC/ETH/SOL/XRP 15-minute rounds,
       Nov 27 - Dec 2 2026; official results from rounds.db. Day .db files as arguments.
Entry: $10 at the side's best ask at the first second from E s after the round opens (E = 30, 60, 120, 300) where
       the side qualifies (looked for during 30 s), taker fee rate*p*(1-p) per share (BTC 0.05, others 0.01).
Side:  LEADER     the side with the higher ask, if its ask is 50-65c (above ~66c a +50% target is out of reach)
       UNDERDOG   the cheaper side, if its ask is 20-45c
       PREV       the side that won the previous 15-minute round of that coin, if its ask is 40-65c
Exit:  HOLD       hold to the official result
       TP30/TP50/TP100  sell all shares at the best bid the first second that the sale (after its taker fee)
                  returns >= stake * (1 + X) counting the buy fee; otherwise hold to the result.
       TP50+CUT   TP50, and with 60 s left sell what is held if the bid is under half the entry price
       Sales assume the whole position sells at the best bid (thin books would make real sales a bit worse).
PASS RULE (as the other tests): money per trade > 0 in the first 60% (by time) AND the last 40% (>= 40 trades),
and mean / standard error >= 2 over all data. About 70 lines are tested, so ~2 can pass by luck.
"""
import bisect
import collections
import json
import math
import os
import sqlite3
import statistics
import sys
import time
from array import array
from datetime import datetime, timezone

STAKE = 10.0
R = sqlite3.connect("file:real_data/market_rec/rounds.db?mode=ro", uri=True)
ROUNDS = []
for coin, rts, ets, res, fs in R.execute(
        "select coin, round_ts, end_ts, result, fee_schedule from rounds where tf='15m' and result in ('UP','DOWN')"):
    ROUNDS.append(dict(coin=coin, r=rts, end=ets, res=res, rate=json.loads(fs).get("rate", 0.05) if fs else 0.05))
ROUNDS.sort(key=lambda d: d["r"])
PREV = {}
last = {}
for rd in ROUNDS:
    p = last.get(rd["coin"])
    if p and rd["r"] - p["r"] == 900:
        PREV[(rd["coin"], rd["r"])] = p["res"]
    last[rd["coin"]] = rd
TOK = {}
for tok, coin, rts, side in R.execute("select tok, coin, round_ts, side from tokens where tf='15m'"):
    TOK[(coin, rts, side)] = tok
ONLY = os.environ.get("PM_COIN")              # PM_COIN=eth runs the test on one coin only
if ONLY:
    TOK = {k: v for k, v in TOK.items() if k[0] == ONLY}
WANT = set(TOK.values())

QT, QB, QA = {}, {}, {}
t0 = time.time()
for f in sys.argv[1:]:
    D = sqlite3.connect(f"file:{f}?mode=ro" + ("" if f.startswith("real_data") else "&immutable=1"), uri=True)
    lastq = {}
    for tok, ts, bid, ask in D.execute("select tok, ts_recv, bid, ask from quotes"):
        if tok in WANT:
            lastq[(tok, int(ts))] = (bid, ask)
    for (tok, s), (b, a) in lastq.items():
        if tok not in QT:
            QT[tok], QB[tok], QA[tok] = array("d"), array("d"), array("d")
        QT[tok].append(s); QB[tok].append(b if b is not None else -1); QA[tok].append(a if a is not None else -1)
    print(f"loaded {f.split('/')[-1]} ({time.time() - t0:.0f} s)", file=sys.stderr)
for tok in QT:
    idx = sorted(range(len(QT[tok])), key=QT[tok].__getitem__)
    QT[tok] = array("d", (QT[tok][i] for i in idx)); QB[tok] = array("d", (QB[tok][i] for i in idx))
    QA[tok] = array("d", (QA[tok][i] for i in idx))


def quote(rd, side, ts, max_age=5):
    tok = TOK.get((rd["coin"], rd["r"], side))
    if tok not in QT:
        return None
    i = bisect.bisect_right(QT[tok], ts) - 1
    if i < 0 or ts - QT[tok][i] > max_age:
        return None
    b, a = QB[tok][i], QA[tok][i]
    return (b if b > 0 else None, a if a > 0 else None)


HAVE = [rd for rd in ROUNDS if TOK.get((rd["coin"], rd["r"], "UP")) in QT]
SPLIT = HAVE[int(len(HAVE) * 0.6)]["r"]
print(f"{len(HAVE)} 15-minute rounds with books; split at {datetime.fromtimestamp(SPLIT, timezone.utc):%m-%d %H:%M} UTC")


def pick(rd, how, ts):
    qu, qd = quote(rd, "UP", ts), quote(rd, "DOWN", ts)
    if not qu or not qd or qu[1] is None or qd[1] is None:
        return None
    if how == "LEADER":
        side, a = ("UP", qu[1]) if qu[1] >= qd[1] else ("DOWN", qd[1])
        return (side, a) if 0.50 <= a <= 0.65 else None
    if how == "UNDERDOG":
        side, a = ("UP", qu[1]) if qu[1] < qd[1] else ("DOWN", qd[1])
        return (side, a) if 0.20 <= a <= 0.45 else None
    side = PREV.get((rd["coin"], rd["r"]))
    if not side:
        return None
    a = qu[1] if side == "UP" else qd[1]
    return (side, a) if 0.40 <= a <= 0.65 else None


def run(rd, side, ts0, px, exit_rule):
    rate = rd["rate"]
    n = STAKE / px
    buy_fee = rate * px * (1 - px) * n
    won = side == rd["res"]
    hold = (n if won else 0.0) - STAKE - buy_fee
    if exit_rule == "HOLD":
        return hold, won
    x = {"TP30": 0.3, "TP50": 0.5, "TP100": 1.0, "TP50+CUT": 0.5}[exit_rule]
    for ts in range(ts0 + 1, rd["end"]):
        q = quote(rd, side, ts)
        if not q or q[0] is None:
            continue
        b = q[0]
        back = n * b - rate * b * (1 - b) * n
        if back - buy_fee >= STAKE * (1 + x):
            return back - STAKE - buy_fee, True
        if exit_rule == "TP50+CUT" and ts >= rd["end"] - 60 and b < px / 2:
            return back - STAKE - buy_fee, False
    return hold, won


def stats(T):
    n = len(T)
    if not n:
        return None
    pn = [t[1] for t in T]
    m = sum(pn) / n
    se = statistics.pstdev(pn) / math.sqrt(n) if n > 1 else 1e9
    a = [x for r, x, *_ in T if r < SPLIT]; b = [x for r, x, *_ in T if r >= SPLIT]
    ok = len(b) >= 40 and a and sum(a) > 0 and sum(b) > 0 and se > 0 and m / se >= 2
    return dict(n=n, m=m, t=m / se if se else 0, w=sum(t[2] for t in T) / n, px=sum(t[3] for t in T) / n,
                tot=sum(pn), a=sum(a) / len(a) if a else 0, b=sum(b) / len(b) if b else 0, nb=len(b), ok=ok)


def fmt(name, s):
    if not s:
        return
    print(f"    {name:10s} n={s['n']:4d} made money {s['w']:5.1%} avg entry {s['px'] * 100:4.1f}c  ${s['m']:+5.2f}/trade "
          f"(t={s['t']:+4.1f}) total ${s['tot']:+8.2f}  first60% ${s['a']:+5.2f} last40% ${s['b']:+5.2f} (n={s['nb']})"
          f"{'  <== PASSES' if s['ok'] else ''}")


EXITS = ("HOLD", "TP30", "TP50", "TP100", "TP50+CUT")
for how in ("LEADER", "UNDERDOG", "PREV"):
    for E in (30, 60, 120, 300):
        for who in ("all", "btc"):
            res = collections.defaultdict(list)
            for rd in HAVE:
                if who == "btc" and rd["coin"] != "btc":
                    continue
                e = None
                for ts in range(rd["r"] + E, rd["r"] + E + 31):
                    e = pick(rd, how, ts)
                    if e:
                        break
                if not e:
                    continue
                side, px = e
                for ex in EXITS:
                    pnl, ok = run(rd, side, ts, px, ex)
                    res[ex].append((rd["r"], pnl, pnl > 0, px))
            print(f"\n{how} entry {E} s after the open, {who}:")
            for ex in EXITS:
                fmt(ex, stats(res[ex]))
