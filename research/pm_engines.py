"""
Four research engines on the real order books we have (user's pasted plan, 2026-11-28).

PRE-REGISTERED 2026-11-28, before running.
DATA  real_data/pm_ws/ws_ticks.db: BTC 5m rounds since 2026-11-26 with every best bid/ask change of the UP and
      DOWN books and every executed trade with its aggressive side (~0.1 s). Round results: Polymarket.
      Rounds are split in time order: 1st half to fit/choose, 2nd half to judge.
COSTS taker fee 0.07*p*(1-p) per share; resting (maker) orders pay none; $10 a trade; 1 s latency on entries.

0. FIRST PASSAGE: buying at the ask at a given moment, how often does the best bid reach a target price before
   the round ends, versus a fairly priced contract (entry mid / target), and what does "sell at the target
   (maker), else hold to the result" earn after costs?
1. CONTRACT SCALPING (no previous-winner condition, both UP and DOWN): enter at 10/30/60/90/120 s at the ask
   if 20-80c; a resting sell at +5/10/15/20/30% net; if not filled within 15/30/60/120 s (or 5 s before the
   end), sell at the bid. 100 settings x 2 sides. Not choosing a winner: report how many settings make money in
   BOTH halves and the average over all settings. A setting chosen on the 1st half is judged on the 2nd.
2. ORDER FLOW: every 5 s from 15 s to 270 s of each round: aggressive buy-minus-sell flow of the UP side
   (a DOWN buy counts as UP selling), over the last 1/3/5/10/30 s. Target: change in the UP mid 5/10/15/30 s
   later. Linear model fitted on the 1st half; on the 2nd half: correlation, and a trade (buy the side the model
   favours at the ask, sell at the bid after the horizon) only when the predicted move exceeds the cost.
   USEFUL only if those 2nd-half trades make money.
3. MARKET MAKING (upper bound, no queue): for every executed trade, the resting side's result: the price it got
   versus the mid 5/30/60 s later and versus settlement (cents a share). Positive = makers earn after adverse
   selection. Real makers also wait in a queue and compete, so they do worse than this.
4. ARBITRAGE: every second, UP ask + DOWN ask (buy both, $1 at settlement) and UP bid + DOWN bid (sell both):
   how often is it profitable after taker fees on both legs, and by how much.
Research only: public data, places no orders.
"""
import bisect
import json
import os
import sqlite3
import sys
from collections import defaultdict

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
STAKE, R, LAT = 10.0, 300, 1.0
RNG = np.random.default_rng(3)


def fee(p, n):
    return n * 0.07 * p * (1 - p)


def ci(v):
    v = np.asarray(v, dtype=float)
    if len(v) < 5:
        return float("nan"), float("nan")
    b = v[RNG.integers(0, len(v), (2000, len(v)))].mean(1)
    return np.percentile(b, 2.5), np.percentile(b, 97.5)


class Book:
    def __init__(self, rows):
        self.t = [r[0] for r in rows]
        self.b = [r[1] for r in rows]
        self.a = [r[2] for r in rows]

    def at(self, t, max_age=10.0):
        i = bisect.bisect_right(self.t, t) - 1
        if i < 0 or t - self.t[i] > max_age or self.b[i] is None or self.a[i] is None:
            return None, None
        return self.b[i], self.a[i]

    def first_bid_at_or_above(self, t0, t1, price):
        i = bisect.bisect_right(self.t, t0)
        while i < len(self.t) and self.t[i] < t1:
            if self.b[i] is not None and self.b[i] >= price:
                return self.t[i]
            i += 1
        return None


def load():
    db = sqlite3.connect(f"file:{ROOT}/real_data/pm_ws/ws_ticks.db?mode=ro", uri=True)
    rounds = sorted(r for (r,) in db.execute("select distinct round_ts from book"))
    from pm_limit_exit_test import winners
    old = os.getcwd()
    os.chdir(ROOT)
    try:
        win = winners(rounds)
    finally:
        os.chdir(old)
    out = []
    for s in rounds:
        if s not in win:
            continue
        bk = {lab: Book(db.execute("select ts_recv, best_bid, best_ask from book where round_ts=? and label=? "
                                   "order by ts_recv", (s, lab)).fetchall()) for lab in ("UP", "DOWN")}
        if len(bk["UP"].t) < 50 or len(bk["DOWN"].t) < 50:
            continue
        tr = db.execute("select ts_recv, label, price, size, side from trades where round_ts=? order by ts_recv",
                        (s,)).fetchall()
        out.append(dict(s=s, win=win[s], bk=bk, tr=tr))
    return out


# ------------------------------------------------------------------ 0. first passage
def first_passage(rounds):
    print("\n0. FIRST PASSAGE: buy at the ask, resting sell at the target, else hold to the result")
    print("   entry   target  trades  hit before end  fair rate  per $10 (95%)       if never hit: avg")
    h = len(rounds) // 2
    for lo, hi, tgt in ((0.50, 0.60, 0.70), (0.50, 0.60, 0.65), (0.30, 0.40, 0.50), (0.60, 0.70, 0.80), (0.70, 0.80, 0.90)):
        v, hits, fair, miss = [], [], [], []
        for r in rounds:
            for side in ("UP", "DOWN"):
                for e in (10, 30, 60, 90, 120):
                    b, a = r["bk"][side].at(r["s"] + e + LAT)
                    if a is None or not lo <= a < hi:
                        continue
                    n = STAKE / a
                    comm = fee(a, n)
                    t_hit = r["bk"][side].first_bid_at_or_above(r["s"] + e + LAT, r["s"] + R, tgt)
                    won = r["win"] == side
                    pnl = (n * tgt if t_hit else n * won) - STAKE - comm
                    v.append(pnl)
                    hits.append(t_hit is not None)
                    fair.append(min(1.0, ((a + b) / 2) / tgt))
                    if not t_hit:
                        miss.append(pnl)
                    break                                   # one entry per round and side
        if len(v) < 10:
            continue
        lo_ci, hi_ci = ci(v)
        print(f"   {int(lo * 100)}-{int(hi * 100)}c   {int(tgt * 100)}c   {len(v):5d}     {np.mean(hits) * 100:5.1f}%       "
              f"{np.mean(fair) * 100:5.1f}%   {np.mean(v):+.2f}$ ({lo_ci:+.2f} to {hi_ci:+.2f})   {np.mean(miss) if miss else float('nan'):+.2f}$")


# ------------------------------------------------------------------ 1. scalping
ENTRIES, TARGETS, HOLDS = (10, 30, 60, 90, 120), (0.05, 0.10, 0.15, 0.20, 0.30), (15, 30, 60, 120)


def scalp(r, side, e, tgt, hold):
    bk = r["bk"][side]
    t0 = r["s"] + e + LAT
    b, a = bk.at(t0)
    if a is None or not 0.20 <= a <= 0.80:
        return None
    n = STAKE / a
    comm = fee(a, n)
    lp = (STAKE + comm + tgt * STAKE) / n
    lp = np.ceil(lp * 100 - 1e-9) / 100
    t_end = min(t0 + hold, r["s"] + R - 5)
    if lp < 1 and bk.first_bid_at_or_above(t0, t_end, lp):
        return n * lp - STAKE - comm
    b2, _ = bk.at(t_end, max_age=30)
    if b2 is None:
        return None
    return n * b2 - fee(b2, n) - STAKE - comm


def scalping(rounds):
    h = len(rounds) // 2
    res = {}
    for e in ENTRIES:
        for tgt in TARGETS:
            for hold in HOLDS:
                for side_rule in ("UP", "DOWN"):
                    va, vb = [], []
                    for i, r in enumerate(rounds):
                        x = scalp(r, side_rule, e, tgt, hold)
                        if x is not None:
                            (va if i < h else vb).append(x)
                    res[(e, tgt, hold, side_rule)] = (np.array(va), np.array(vb))
    means = np.array([np.r_[a, b].mean() for a, b in res.values() if len(a) + len(b)])
    both = sum(1 for a, b in res.values() if len(a) and len(b) and a.mean() > 0 and b.mean() > 0)
    print(f"\n1. CONTRACT SCALPING: {len(res)} settings (entry time x target x max hold x side), {len(rounds)} rounds")
    print(f"   average over all settings {means.mean():+.2f}$ a $10 trade; best {means.max():+.2f}$, worst {means.min():+.2f}$; "
          f"settings making money in BOTH halves: {both} of {len(res)}")
    best = max(res, key=lambda k: res[k][0].mean() if len(res[k][0]) > 20 else -9)
    a, b = res[best]
    print(f"   best on the 1st half: entry {best[0]} s, target +{int(best[1] * 100)}%, hold {best[2]} s, {best[3]}: "
          f"1st half {a.mean():+.2f}$ ({len(a)}) -> 2nd half {b.mean():+.2f}$ ({len(b)}, 95% {ci(b)[0]:+.2f} to {ci(b)[1]:+.2f})")
    for tgt in TARGETS:
        v = np.concatenate([np.r_[a, b] for k, (a, b) in res.items() if k[1] == tgt])
        print(f"   target +{int(tgt * 100):2d}%: all entries/holds/sides {v.mean():+.2f}$ a trade over {len(v)} trades")


# ------------------------------------------------------------------ 2. order flow
WINDOWS, HORIZONS = (1, 3, 5, 10, 30), (5, 10, 15, 30)


def flow_samples(r):
    tr = r["tr"]
    ts = np.array([x[0] for x in tr]) if tr else np.array([])
    # UP-equivalent aggressive notional: buying UP or selling DOWN pushes UP up
    sgn = np.array([(1 if (lab == "UP") == (sd == "BUY") else -1) * p * sz for _, lab, p, sz, sd in tr]) if tr else np.array([])
    out = []
    for k in range(15, 271, 5):
        t = r["s"] + k
        b, a = r["bk"]["UP"].at(t, 5)
        if a is None:
            continue
        mid = (a + b) / 2
        feats = []
        for w in WINDOWS:
            m = (ts > t - w) & (ts <= t)
            tot = np.abs(sgn[m]).sum()
            feats.append(sgn[m].sum() / tot if tot > 0 else 0.0)
        fut = {}
        for hz in HORIZONS:
            b2, a2 = r["bk"]["UP"].at(t + hz, 5)
            fut[hz] = ((a2 + b2) / 2 - mid) if a2 is not None else None
        db, da = r["bk"]["DOWN"].at(t, 5)
        out.append(dict(r=r, t=t, x=feats, fut=fut, up=(b, a), down=(db, da)))
    return out


def order_flow(rounds):
    h = len(rounds) // 2
    A = [s for r in rounds[:h] for s in flow_samples(r)]
    B = [s for r in rounds[h:] for s in flow_samples(r)]
    print(f"\n2. ORDER FLOW: {len(A)} samples (1st half) / {len(B)} (2nd half), every 5 s")
    for hz in HORIZONS:
        a = [s for s in A if s["fut"][hz] is not None]
        b = [s for s in B if s["fut"][hz] is not None]
        Xa = np.c_[np.ones(len(a)), [s["x"] for s in a]]
        ya = np.array([s["fut"][hz] for s in a])
        w, *_ = np.linalg.lstsq(Xa, ya, rcond=None)
        Xb = np.c_[np.ones(len(b)), [s["x"] for s in b]]
        yb = np.array([s["fut"][hz] for s in b])
        pred = Xb @ w
        corr = np.corrcoef(pred, yb)[0, 1]
        trades = []
        for s, p in zip(b, pred):
            side = "UP" if p > 0 else "DOWN"
            bid, ask = s["up"] if side == "UP" else s["down"]
            if ask is None or not 0.05 <= ask <= 0.95:
                continue
            cost = (ask - bid) + 2 * 0.07 * ask * (1 - ask)
            if abs(p) <= cost:
                continue
            b2, a2 = s["r"]["bk"][side].at(s["t"] + hz + LAT, 5)
            if b2 is None:
                continue
            n = STAKE / ask
            trades.append(n * b2 - fee(b2, n) - STAKE - fee(ask, n))
        trades = np.array(trades)
        c = ci(trades) if len(trades) >= 5 else (float("nan"), float("nan"))
        print(f"   {hz:2d} s ahead: 2nd-half correlation {corr:+.3f}; trades when the predicted move beats the cost: "
              f"{len(trades)}, {trades.mean() if len(trades) else float('nan'):+.2f}$ (95% {c[0]:+.2f} to {c[1]:+.2f})"
              f"  {'USEFUL' if len(trades) >= 5 and trades.mean() > 0 else ''}")
    # plain relation: 10 s flow vs next 10 s move, by flow group
    all_s = [s for s in A + B if s["fut"][10] is not None]
    f10 = np.array([s["x"][3] for s in all_s])
    m10 = np.array([s["fut"][10] for s in all_s])
    for lo, hi, lab in ((-1.01, -0.5, "mostly selling UP"), (-0.5, 0.5, "mixed"), (0.5, 1.01, "mostly buying UP")):
        k = (f10 > lo) & (f10 <= hi)
        print(f"   last 10 s flow {lab:18s}: {k.sum():5d} samples, UP mid moved {m10[k].mean() * 100:+.2f}c over the next 10 s")


# ------------------------------------------------------------------ 3. market making
def market_making(rounds):
    out = defaultdict(list)
    wts = defaultdict(list)
    for r in rounds:
        for t, lab, p, sz, sd in r["tr"]:
            if t > r["s"] + R - 1:
                continue
            maker_bought = sd == "SELL"                      # aggressor sold -> resting buyer
            sg = 1 if maker_bought else -1
            for hz in (5, 30, 60):
                b, a = r["bk"][lab].at(t + hz, 10)
                if a is not None:
                    out[hz].append(sg * ((a + b) / 2 - p))
                    wts[hz].append(sz)
            settle = 1.0 if r["win"] == lab else 0.0
            out["settle"].append(sg * (settle - p))
            wts["settle"].append(sz)
    print(f"\n3. MARKET MAKING (upper bound, no queue): resting side's result per share, size-weighted, "
          f"{len(out['settle'])} executed trades")
    for k in (5, 30, 60, "settle"):
        v, w = np.array(out[k]), np.array(wts[k])
        lab = f"{k} s later" if k != "settle" else "at settlement"
        print(f"   vs the mid {lab:14s}: {np.average(v, weights=w) * 100:+.2f}c a share  (unweighted {v.mean() * 100:+.2f}c)")


# ------------------------------------------------------------------ 4. arbitrage
def arbitrage(rounds):
    secs, buy_ok, sell_ok, gross_buy, gross_sell = 0, 0, 0, [], []
    for r in rounds:
        for k in range(1, R):
            t = r["s"] + k
            ub, ua = r["bk"]["UP"].at(t, 3)
            db, da = r["bk"]["DOWN"].at(t, 3)
            if None in (ub, ua, db, da):
                continue
            secs += 1
            cost = ua + da + 0.07 * ua * (1 - ua) + 0.07 * da * (1 - da)
            gross_buy.append(1 - (ua + da))
            if cost < 1:
                buy_ok += 1
            proceeds = ub + db - 0.07 * ub * (1 - ub) - 0.07 * db * (1 - db)
            gross_sell.append(ub + db - 1)
            if proceeds > 1:
                sell_ok += 1
    gb, gs = np.array(gross_buy), np.array(gross_sell)
    print(f"\n4. ARBITRAGE: {secs} seconds of both books")
    print(f"   UP ask + DOWN ask: below $1 in {np.mean(gb > 0) * 100:.2f}% of seconds, equal in {np.mean(np.abs(gb) < 1e-9) * 100:.1f}%, "
          f"median {100 - np.median(gb) * 100:.1f}c; profitable after fees in {buy_ok} seconds")
    print(f"   UP bid + DOWN bid: above $1 in {np.mean(gs > 0) * 100:.2f}% of seconds, median {100 + np.median(gs) * 100:.1f}c; "
          f"profitable after fees in {sell_ok} seconds")


def main():
    rounds = load()
    print(f"{len(rounds)} BTC 5-minute rounds with tick-level UP and DOWN books and trades "
          f"({sum(len(r['tr']) for r in rounds)} executed trades)")
    first_passage(rounds)
    scalping(rounds)
    order_flow(rounds)
    market_making(rounds)
    arbitrage(rounds)


if __name__ == "__main__":
    main()
