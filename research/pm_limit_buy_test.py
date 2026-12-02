"""User's choice 2026-12-02: test LIMIT (maker) buy orders instead of buying at the ask.

PRE-REGISTERED 2026-12-02 ~20:45 UTC, before the first run. Research only; places no orders.

Why: research/pm_ideas_grid_test.py found that buying the favourite at the ask is about break-even; the spread
and the taker fee (BTC 0.05*p*(1-p), ETH/SOL/XRP 0.01*p*(1-p) per share) eat the small edge. A resting limit buy
pays no fee (Polymarket charges takers only; the maker rebate is counted as 0) and does not cross the spread.
The danger is adverse selection: a resting buy tends to fill when the price is falling (the trade turning bad).

Data:  real_data/market_rec recorded books, BTC/ETH/SOL/XRP 5m and 15m rounds, Nov 27 - Dec 2 2026.
       quotes (best bid/ask, one point a second), depth snapshots (to know the queue ahead of us), trades.
       Check before writing: taker SELL prints sit at the bid, taker BUY prints at the ask; trades printed at or
       below the bid also come from matches with the other token, so every print on our token counts.
Order: $10 buy, shares = 10 / limit price, posted at time P before the close, cancelled at 20 s before the close
       if not filled; a fill is held to the official result. One order per round.
Rules (side = the favourite: the side whose best bid is inside the band at P):
  JOIN      limit at the favourite's best bid
  IMPROVE   limit at best bid + 1c when the spread is >= 2c (we become the best bid, no queue), else join
  TAKER     reference: buy the same side at its ask at P, taker fee, same rounds
  bands: favourite best bid 59-79c (like the current rule) and 80-94c
  P: 5m 240 / 180 / 120 s left; 15m 600 / 300 / 120 s left
Fill models (a print on our token at price q after we post):
  THROUGH  filled only when q < our price (the price traded through our level) - the most cautious
  QUEUE    also filled when prints AT our price add up to more than the queue ahead of us (size at our price in
           the last depth snapshot before posting, 0 for IMPROVE) plus our own shares; cancellations ahead of us
           are ignored (cautious)
  TOUCH    filled by any print at q <= our price - the most optimistic
PASS RULE (same as the ideas test): money per trade > 0 in the first 60% (by time) and the last 40% with >= 40
trades in the last 40%, and mean/standard error >= 2 over all data. Judged on QUEUE; THROUGH must not be negative.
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
for coin, tf, rts, ets, res, fs in R.execute(
        "select coin, tf, round_ts, end_ts, result, fee_schedule from rounds "
        "where tf in ('5m','15m') and result in ('UP','DOWN')"):
    ROUNDS.append(dict(coin=coin, tf=tf, r=rts, end=ets, res=res, rate=json.loads(fs).get("rate", 0.05) if fs else 0.05))
TOK = {}
for tok, coin, tf, rts, side in R.execute("select tok, coin, tf, round_ts, side from tokens where tf in ('5m','15m')"):
    TOK[(coin, tf, rts, side)] = tok
ONLY = os.environ.get("PM_COIN")              # PM_COIN=eth runs the test on one coin only
if ONLY:
    TOK = {k: v for k, v in TOK.items() if k[0] == ONLY}
WANT = set(TOK.values())
POSTS = {"5m": (240, 180, 120), "15m": (600, 300, 120)}
TARGETS = collections.defaultdict(list)          # tok -> post timestamps (for depth snapshots)
for rd in ROUNDS:
    for side in ("UP", "DOWN"):
        t = TOK.get((rd["coin"], rd["tf"], rd["r"], side))
        if t is not None:
            TARGETS[t] += [rd["end"] - p for p in POSTS[rd["tf"]]]

QT, QB, QA = {}, {}, {}
TR = collections.defaultdict(list)               # tok -> [(ts, price, size)]
DEP = {}                                         # (tok, post_ts) -> (snapshot ts, bids text)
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
    for tok, ts, p, sz in D.execute("select tok, ts_recv, price, size from trades"):
        if tok in WANT:
            TR[tok].append((ts, p, sz))
    for ts, tok, bids in D.execute("select ts, tok, bids from depth"):
        for pt in TARGETS.get(tok, ()):
            if 0 <= pt - ts <= 10:
                k = (tok, pt)
                if k not in DEP or DEP[k][0] < ts:
                    DEP[k] = (ts, bids)
    print(f"loaded {f.split('/')[-1]} ({time.time() - t0:.0f} s)", file=sys.stderr)
for tok in QT:
    idx = sorted(range(len(QT[tok])), key=QT[tok].__getitem__)
    QT[tok] = array("d", (QT[tok][i] for i in idx)); QB[tok] = array("d", (QB[tok][i] for i in idx))
    QA[tok] = array("d", (QA[tok][i] for i in idx))
for v in TR.values():
    v.sort()
TRT = {k: [x[0] for x in v] for k, v in TR.items()}


def quote(tok, ts, max_age=5):
    if tok not in QT:
        return None
    i = bisect.bisect_right(QT[tok], ts) - 1
    if i < 0 or ts - QT[tok][i] > max_age:
        return None
    b, a = QB[tok][i], QA[tok][i]
    return (b if b > 0 else None, a if a > 0 else None)


def queue_ahead(tok, post, price):
    snap = DEP.get((tok, post))
    if not snap or not snap[1]:
        return None
    for lvl in snap[1].split(","):
        if ":" in lvl:
            p, s = lvl.split(":")
            if abs(float(p) - price) < 1e-6:
                return float(s)
    return 0.0


def filled(tok, start, stop, price, ahead, shares, model):
    """True if a resting buy at `price` posted at `start` fills before `stop` under the fill model."""
    if tok not in TR:
        return False
    i = bisect.bisect_right(TRT[tok], start)
    vol = 0.0
    for ts, p, sz in TR[tok][i:]:
        if ts >= stop:
            break
        if p < price - 1e-9:
            return True
        if abs(p - price) < 1e-9:
            if model == "TOUCH":
                return True
            if model == "QUEUE":
                vol += sz
                if vol >= ahead + shares:
                    return True
    return False


HAVE = [rd for rd in ROUNDS if TOK.get((rd["coin"], rd["tf"], rd["r"], "UP")) in QT]
HAVE.sort(key=lambda d: d["r"])
SPLIT = HAVE[int(len(HAVE) * 0.6)]["r"]
print(f"{len(HAVE)} rounds with books; split at {datetime.fromtimestamp(SPLIT, timezone.utc):%m-%d %H:%M} UTC")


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
                a=sum(a) / len(a) if a else 0, b=sum(b) / len(b) if b else 0, nb=len(b), ok=ok, tot=sum(pn))


def fmt(name, s, extra=""):
    if not s:
        print(f"    {name:26s} no trades"); return
    print(f"    {name:26s} n={s['n']:4d} won {s['w']:5.1%} avg price {s['px'] * 100:4.1f}c  ${s['m']:+5.2f}/trade "
          f"(t={s['t']:+4.1f}) total ${s['tot']:+8.2f}  first60% ${s['a']:+5.2f} last40% ${s['b']:+5.2f}"
          f"{extra}{'  <== PASSES' if s['ok'] else ''}")


CANCEL = 20
for tf in ("5m", "15m"):
    for P in POSTS[tf]:
        for lo, hi in ((0.59, 0.79), (0.80, 0.94)):
            for who in ("all", "btc", "cheap-fee coins"):
                res = collections.defaultdict(list)
                posted = 0
                for rd in HAVE:
                    if rd["tf"] != tf or (who == "btc" and rd["coin"] != "btc") or \
                            (who == "cheap-fee coins" and rd["coin"] == "btc"):
                        continue
                    post = rd["end"] - P
                    fav = None
                    for side in ("UP", "DOWN"):
                        tok = TOK.get((rd["coin"], tf, rd["r"], side))
                        q = quote(tok, post)
                        if q and q[0] is not None and q[1] is not None and lo <= q[0] <= hi:
                            fav = (side, tok, q[0], q[1])
                    if not fav:
                        continue
                    side, tok, bid, ask = fav
                    won = side == rd["res"]
                    posted += 1
                    # taker reference
                    n = STAKE / ask
                    res["TAKER at ask"].append((rd["r"], (n if won else 0) - STAKE - rd["rate"] * ask * (1 - ask) * n, won, ask))
                    for rule in ("JOIN", "IMPROVE"):
                        price = bid + 0.01 if (rule == "IMPROVE" and ask - bid >= 0.0199) else bid
                        price = round(price, 3)
                        ahead = 0.0 if price > bid + 1e-9 else queue_ahead(tok, post, price)
                        if ahead is None:
                            ahead = 1e12                      # no depth snapshot: QUEUE cannot fill
                        n = STAKE / price
                        for model in ("THROUGH", "QUEUE", "TOUCH"):
                            if filled(tok, post, rd["end"] - CANCEL, price, ahead, n, model):
                                res[f"{rule} {model}"].append((rd["r"], (n if won else 0) - STAKE, won, price))
                            res[f"{rule} {model} unfilled-won"].append(won)
                print(f"\n{tf}  post {P} s left, favourite bid {lo * 100:.0f}-{hi * 100:.0f}c, {who}: {posted} rounds")
                fmt("TAKER at ask", stats(res["TAKER at ask"]))
                for rule in ("JOIN", "IMPROVE"):
                    for model in ("THROUGH", "QUEUE", "TOUCH"):
                        T = res[f"{rule} {model}"]
                        fmt(f"{rule} {model}", stats(T), f"  fill rate {len(T) / max(1, posted):4.0%}")
