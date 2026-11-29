"""
Do the extra per-trade variables (user's list, 2026-11-28) tell good trend trades from bad ones?

PRE-REGISTERED 2026-11-28, before running.
Trades: the current local rule. Buy the previous round's winner 10 s into the round, only at 50-85c; $10 (5m) or
$20 (15m); resting limit sells for half at +30% and the rest at +45% (no fee); last 60 s sell under 30c;
else hold to the result. Taker fee on the buy and on market sales, 1c spread on minute prices.

Two data sets:
  HISTORY  all cached rounds (5m ~13,600, 15m ~6,600). Polymarket price ~1 point a minute (entry = first
           price at or after 10 s), so max / min price and target touches are UNDER-counted here.
  BOOK     real order-book prices for BTC 5m rounds: polymarket_sentinel/round_recorder.db (best bid/ask and
           book depth every ~2 s, 2026-11-22 to 11-27) and real_data/pm_ws/ws_ticks.db (every change, from
           11-26; used where the first has no round). Accurate max / min price, target touches and times.
Variables (all signed so that + means "in favour of our side"):
  streak3     how many of the last 3 rounds our side won (1-3; the last one always)
  prev_move   BTC's move during the previous round ($)
  mom1/3/5/15 BTC's move over the last 1 / 3 / 5 / 15 minutes before the round ($)
  green15     share of the last 15 one-minute candles that closed our way
  cur_move    BTC's move from the round's open to the entry (1-second candles, $)
  book_imb    BOOK only: Polymarket book imbalance for our side at entry, (bid size - ask size)/(total)
              within 5c of the best prices; also Binance top-20 book imbalance and last-minute buy-sell flow
Outcomes per trade: realized P&L, P&L if held to the result, won the round, touched TP1 / TP2, highest and
lowest price after entry, seconds to TP1 / TP2.
Tests:
  1. Each variable: trades split in 3 equal groups by the variable (cut points from the 1st half of the data).
     USEFUL only if the best group, picked on the 1st half, beats the average on the 2nd half by >= $0.30 a
     $10 trade AND makes money on the 2nd half.
  2. All variables together: a straight-line score fitted on the 1st half (least squares on realized P&L);
     on the 2nd half, take only the top 30% by score. USEFUL only if those trades make money on the 2nd half.
  3. Target touches: how often the price touched +30% / +45% versus the rate a fairly-priced contract would
     give (entry price / target price), and the break-even touch rate.
Research only: public data, places no orders.
"""
import bisect
import json
import math
import os
import sqlite3
import sys
from collections import defaultdict

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "real_data", "pm15m")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
FEE, SPREAD, T = 0.07, 0.01, 10
VARS = ("streak3", "prev_move", "mom1", "mom3", "mom5", "mom15", "green15", "cur_move")


def fee(p, n):
    return n * FEE * p * (1 - p)


def candles():
    m1 = {t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, "btc_1m.json")))}
    m1.update({t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, "btc_1m_5m.json")))})
    s1 = json.load(open(os.path.join(CACHE, "btc_1s_starts.json")))
    return m1, s1


def features(s, step, side, winners, m1, s1):
    """Variables for a trade on `side` in the round starting at s (None if data is missing)."""
    sg = 1 if side == "Up" else -1
    w = [winners.get(s - k * step) for k in (1, 2, 3)]
    if None in w:
        return None
    f = {"streak3": sum(1 for x in w if x == side)}
    a, b = m1.get(s - step), m1.get(s - 60)
    if not a or not b:
        return None
    f["prev_move"] = sg * (b[1] - a[0])
    for k in (1, 3, 5, 15):
        a = m1.get(s - 60 * k)
        if not a:
            return None
        f[f"mom{k}"] = sg * (b[1] - a[0])
    last15 = [m1.get(s - 60 * k) for k in range(1, 16)]
    if None in last15:
        return None
    f["green15"] = sum(1 for o, c in last15 if sg * (c - o) > 0) / 15
    sec = s1.get(str(s))
    if not sec:
        return None
    sec = {o: (op, cl) for o, op, cl in sec}
    if 0 not in sec or T - 1 not in sec:
        return None
    f["cur_move"] = sg * (sec[T - 1][1] - sec[0][0])
    return f


def run_exits(px, path, stake, won, end):
    """path = [(t, bid)] after entry. Returns realized, held, touched1, touched2, t1, t2, max, min."""
    n = stake / px
    comm = fee(px, n)
    l1, l2 = (stake + comm + 0.30 * stake) / n, (stake + comm + 0.45 * stake) / n
    left, cash, half, t1, t2, done = n, 0.0, False, None, None, False
    path = [(t, b) for t, b in path if b is not None and b > 0]
    hi = max((b for _, b in path), default=px)
    lo = min((b for _, b in path), default=px)
    for t, b in path:
        if b is None or b <= 0:
            continue
        if t1 is None and b >= l1:
            t1 = t
        if t2 is None and b >= l2:
            t2 = t
        if done:
            continue
        if not half and b >= l1 and l1 < 1:
            cash += n / 2 * l1
            left -= n / 2
            half = True
        if half and left > 0 and b >= l2 and l2 < 1:
            cash += left * l2
            left = 0
            done = True
            continue
        if end - t <= 60 and b < 0.30 and left > 0:
            cash += left * b - fee(b, left)
            left = 0
            done = True
    realized = cash + left * (1.0 if won else 0.0) - stake - comm
    held = n * (1.0 if won else 0.0) - stake - comm
    return dict(realized=realized, held=held, touch1=t1 is not None, touch2=t2 is not None, t1=t1, t2=t2,
                hi=hi, lo=lo, l1=l1, l2=l2)


# ------------------------------------------------------------------ data sets
def history(tf, m1, s1):
    step, stake = (300, 10.0) if tf == "5m" else (900, 20.0)
    rf = "rounds_5m.jsonl" if tf == "5m" else "rounds.jsonl"
    rounds = {}
    for ln in open(os.path.join(CACHE, rf)):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and x.get("winner") and x.get("up"):
            rounds[x["start"]] = x
    winners = {s: x["winner"] for s, x in rounds.items()}
    out = []
    for s in sorted(rounds):
        side = winners.get(s - step)
        if side is None:
            continue
        x = rounds[s]
        nxt = [(t, q) for t, q in x["up"] if s + T <= t <= s + T + 60]
        if not nxt:
            continue
        tp, q = nxt[0]
        px = (q if side == "Up" else 1 - q) + SPREAD
        if not 0.50 <= px <= 0.85:
            continue
        f = features(s, step, side, winners, m1, s1)
        if f is None:
            continue
        path = [(t, (qq if side == "Up" else 1 - qq) - SPREAD) for t, qq in x["up"] if tp < t < s + step]
        o = run_exits(px, path, stake, x["winner"] == side, s + step)
        out.append(dict(s=s, px=px, won=x["winner"] == side, scale=10.0 / stake, **f, **o))
    return out


def book(m1, s1):
    """BTC 5m trades priced on the real order book (round recorder, else live recorder)."""
    rec = sqlite3.connect(f"file:{ROOT}/polymarket_sentinel/round_recorder.db?mode=ro", uri=True)
    winners = {}
    for r, sj in rec.execute("select round_ts, summary_json from rounds where coin='BTC'"):
        o = (json.loads(sj) or {}).get("outcome_official")
        if o in ("UP", "DOWN"):
            winners[int(r)] = "Up" if o == "UP" else "Down"
    series = defaultdict(lambda: defaultdict(list))
    for ts, src, v in rec.execute("select ts, source, value from ticks where coin='BTC' and source in "
                                  "('pm_up_bid','pm_up_ask','pm_book_imb','bn_book_imb','bn_buy_usd','bn_sell_usd') "
                                  "order by ts"):
        series[int(ts) // 300 * 300][src].append((ts, v))
    ws = sqlite3.connect(f"file:{ROOT}/real_data/pm_ws/ws_ticks.db?mode=ro", uri=True)
    ws_rounds = [r for (r,) in ws.execute("select distinct round_ts from book")]
    from pm_limit_exit_test import winners as gamma_winners
    old = os.getcwd()
    os.chdir(ROOT)
    try:
        for k, v in gamma_winners(sorted(set(ws_rounds + [r - 300 for r in ws_rounds] + [r - 600 for r in ws_rounds]
                                             + [r - 900 for r in ws_rounds]) - set(winners))).items():
            winners[k] = "Up" if v == "UP" else "Down"
    finally:
        os.chdir(old)
    out = []
    for s in sorted(set(series) | set(ws_rounds)):
        side = winners.get(s - 300)
        if side is None or s not in winners:
            continue
        sr = series.get(s)
        path, px, imb, extra = None, None, None, {}
        if sr and sr["pm_up_ask"] and sr["pm_up_bid"]:
            asks, bids = sr["pm_up_ask"], sr["pm_up_bid"]
            ta = [t for t, _ in asks]
            i = bisect.bisect_right(ta, s + T) - 1
            j = bisect.bisect_right([t for t, _ in bids], s + T) - 1
            if i >= 0 and j >= 0 and s + T - asks[i][0] <= 5:
                px = asks[i][1] if side == "Up" else 1 - bids[j][1]
                path = ([(t, b) for t, b in bids if s + T < t < s + 300] if side == "Up"
                        else [(t, 1 - a) for t, a in asks if s + T < t < s + 300])
                for key in ("pm_book_imb", "bn_book_imb"):
                    vals = sr[key]
                    k = bisect.bisect_right([t for t, _ in vals], s + T) - 1
                    if k >= 0:
                        extra[key] = (1 if side == "Up" else -1) * vals[k][1]
                buy = sum(v for t, v in sr["bn_buy_usd"] if s + T - 60 <= t <= s + T)
                sell = sum(v for t, v in sr["bn_sell_usd"] if s + T - 60 <= t <= s + T)
                if buy + sell > 0:
                    extra["bn_flow"] = (1 if side == "Up" else -1) * (buy - sell) / (buy + sell)
        if path is None and s in ws_rounds:
            lab = "UP" if side == "Up" else "DOWN"
            bk = ws.execute("select ts_recv, best_bid, best_ask from book where round_ts=? and label=? order by ts_recv",
                            (s, lab)).fetchall()
            ts = [x[0] for x in bk]
            i = bisect.bisect_right(ts, s + T) - 1
            if i >= 0 and s + T - ts[i] <= 10 and bk[i][2]:
                px = bk[i][2]
                path = [(t, b) for t, b, _ in bk[i + 1:] if t < s + 300]
        if path is None or px is None or not 0.50 <= px <= 0.85:
            continue
        f = features(s, 300, side, winners, m1, s1)
        if f is None:
            continue
        o = run_exits(px, path, 10.0, winners[s] == side, s + 300)
        out.append(dict(s=s, px=px, won=winners[s] == side, scale=1.0, **f, **extra, **o))
    return out


# ------------------------------------------------------------------ tests
def money(rows, key="realized"):
    return np.array([r[key] * r["scale"] for r in rows])


def single_variable(rows, var):
    rows = [r for r in rows if var in r]
    if len(rows) < 90:
        return None
    rows.sort(key=lambda r: r["s"])
    h = len(rows) // 2
    a, b = rows[:h], rows[h:]
    cuts = np.percentile([r[var] for r in a], [33.33, 66.67])

    def grp(r):
        return 0 if r[var] <= cuts[0] else 1 if r[var] <= cuts[1] else 2
    stats = []
    for g in range(3):
        ga, gb = [r for r in a if grp(r) == g], [r for r in b if grp(r) == g]
        stats.append(dict(a=money(ga).mean() if ga else np.nan, b=money(gb).mean() if gb else np.nan,
                          na=len(ga), nb=len(gb), t1=np.mean([r["touch1"] for r in ga + gb]) if ga + gb else np.nan,
                          won=np.mean([r["won"] for r in ga + gb]) if ga + gb else np.nan))
    best = int(np.nanargmax([x["a"] for x in stats]))
    avg_b = money(b).mean()
    useful = stats[best]["b"] - avg_b >= 0.30 and stats[best]["b"] > 0
    return dict(stats=stats, best=best, avg_b=avg_b, useful=useful, cuts=cuts)


def combined(rows, vars_):
    rows = [r for r in rows if all(v in r for v in vars_)]
    rows.sort(key=lambda r: r["s"])
    h = len(rows) // 2
    if h < 50:
        return None
    X = np.array([[r[v] for v in vars_] for r in rows], dtype=float)
    y = money(rows)
    mu, sd = X[:h].mean(0), X[:h].std(0) + 1e-9
    Z = np.c_[np.ones(len(X)), (X - mu) / sd]
    coef, *_ = np.linalg.lstsq(Z[:h], y[:h], rcond=None)
    score = Z @ coef
    cut = np.percentile(score[:h], 70)
    top_a, top_b = y[:h][score[:h] >= cut], y[h:][score[h:] >= cut]
    return dict(n=len(rows), top_a=top_a.mean(), top_b=top_b.mean(), nb=len(top_b), all_b=y[h:].mean(),
                coef=dict(zip(vars_, coef[1:])), useful=top_b.mean() > 0)


def touches(rows, label):
    t1 = np.mean([r["touch1"] for r in rows])
    t2 = np.mean([r["touch2"] for r in rows])
    fair1 = np.mean([min(1.0, r["px"] / r["l1"]) for r in rows])
    fair2 = np.mean([min(1.0, r["px"] / r["l2"]) for r in rows])
    won = np.mean([r["won"] for r in rows])
    lost_but_t1 = np.mean([r["touch1"] for r in rows if not r["won"]]) if any(not r["won"] for r in rows) else np.nan
    times1 = [r["t1"] - r["s"] for r in rows if r["t1"] is not None]
    times2 = [r["t2"] - r["s"] for r in rows if r["t2"] is not None]
    rz, hd = money(rows), money(rows, "held")
    types = defaultdict(list)
    for r in rows:
        types["both targets" if r["touch2"] else "TP1 only" if r["touch1"] else "no target"].append(r["realized"] * r["scale"])
    print(f"  {label}: {len(rows)} trades; won the round {won * 100:.1f}% at {np.mean([r['px'] for r in rows]) * 100:.1f}c average")
    print(f"    touched +30% (TP1): {t1 * 100:.1f}%  (a fairly-priced contract would: {fair1 * 100:.1f}%);  "
          f"+45% (TP2): {t2 * 100:.1f}% (fair: {fair2 * 100:.1f}%)")
    print(f"    losing rounds that touched TP1 first: {lost_but_t1 * 100:.1f}%;  median time to TP1 "
          f"{np.median(times1) if times1 else float('nan'):.0f} s, to TP2 {np.median(times2) if times2 else float('nan'):.0f} s")
    print(f"    median highest price after entry {np.median([r['hi'] for r in rows]) * 100:.0f}c, lowest "
          f"{np.median([r['lo'] for r in rows]) * 100:.0f}c")
    for k in ("both targets", "TP1 only", "no target"):
        v = types[k]
        if v:
            print(f"    {k:12s} {len(v) / len(rows) * 100:5.1f}% of trades, average {np.mean(v):+.2f}$")
    print(f"    per $10 trade: with the targets {rz.mean():+.2f}$, held to the result {hd.mean():+.2f}$")


def report(rows, label, vars_):
    print(f"\n=== {label} ===")
    touches(rows, "target touches")
    print("  each variable (3 equal groups; best group picked on the 1st half, judged on the 2nd):")
    for v in vars_:
        r = single_variable(rows, v)
        if r is None:
            continue
        g = r["stats"]
        parts = "  ".join(f"[{['low', 'mid', 'high'][i]}: {g[i]['a']:+.2f} / {g[i]['b']:+.2f}$, TP1 {g[i]['t1'] * 100:.0f}%]"
                          for i in range(3))
        print(f"    {v:10s} {parts}  best={['low', 'mid', 'high'][r['best']]} -> 2nd half {g[r['best']]['b']:+.2f}$ "
              f"vs all {r['avg_b']:+.2f}$  {'USEFUL' if r['useful'] else ''}")
    c = combined(rows, vars_)
    if c:
        print(f"  all variables together: top 30% by score -> 1st half {c['top_a']:+.2f}$, 2nd half {c['top_b']:+.2f}$ "
              f"({c['nb']} trades; all 2nd-half trades {c['all_b']:+.2f}$)  {'USEFUL' if c['useful'] else 'not useful'}")


def main():
    m1, s1 = candles()
    bk = book(m1, s1)
    report(bk, f"REAL ORDER BOOK, BTC 5m ({len(bk)} trades)", VARS + ("pm_book_imb", "bn_book_imb", "bn_flow"))
    for tf in ("5m", "15m"):
        rows = history(tf, m1, s1)
        report(rows, f"HISTORY {tf} ({len(rows)} trades; per $10 of stake; touches under-counted)", VARS)


if __name__ == "__main__":
    main()
