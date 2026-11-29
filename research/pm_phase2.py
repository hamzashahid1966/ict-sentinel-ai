"""
Phase 2 study of the 5-minute trend rule (user's pasted plan, 2026-11-28): settlement first, then exits, price
segments, direction, and whether anything improves on Polymarket's own probability.

PRE-REGISTERED 2026-11-28, before running.
DATA
  BOOK     every BTC 5m round with a real order book: polymarket_sentinel/round_recorder.db (best bid/ask and depth
           every ~2 s, Binance BTC and flow, Nov 22-27) and real_data/pm_ws/ws_ticks.db (every book change,
           every Polymarket trade with its aggressive side, Binance BTC, Nov 26-28). Recorder first where both.
  HISTORY  all cached 5m rounds (Polymarket ~1 price a minute, last trade + 1c as the price paid). Cross-check
           only: too coarse for exits.
EXECUTION (BOOK): the decision at 10 s, filled 1 s later (latency) at the best ASK then; the round recorder's
  ask depth within 5c must cover the order (else the trade is skipped and counted); $10; taker fee
  0.07*p*(1-p) per share on buys and on market sales; resting limit sells pay no fee and fill when the best bid
  reaches their price; settlement on Polymarket's official result.
REPORTING: per trade and per OPPORTUNITY (every round where the rule could look: previous winner known and a
  book at entry), 95% intervals (bootstrap, 2000), first half vs second half in time order.
1. EXITS on the current entry (previous winner, 50-85c):
  CUR current: limit sells half at +30%, rest at +45%; last 60 s sell under 30c
  F hold 100% to settlement           G sell 25% at +30%, hold 75%     H sell 50% at +30%, hold 50%
  I 25% at +30%, 25% at +45%, hold 50%   J hold, except the BTC emergency exit (model E of pm_risk_models)
  K sell 100% at +30%
2. ENTRY PRICE SEGMENTS 50-55 ... 80-85c, settlement and current exits: trades, win rate vs break-even (price
  + fee), P&L with interval, maximum drawdown.
3. DIRECTION, settlement only, any price 3-97c: A previous winner; B the other side; C BTC's first 10 s;
  D previous winner only if the first 10 s agree.
4. CALIBRATION: Polymarket's Up price at 10 s (book mid; history: price) vs results: Brier score, log loss,
  calibration table. Then a logistic model fitted on the 1st half with the market's log-odds plus features
  (previous winner, previous round's BTC move, first-10 s BTC move, price velocity over the first 10 s, BTC
  volatility x log-odds, run of same winners, time of day; on subsets also book imbalance, Polymarket and Binance
  aggressive flow, Binance - Chainlink gap). Judged on the 2nd half: log loss / Brier vs the market alone, and a
  bet when the model beats the ask by 3c+. USEFUL only if the 2nd-half log loss improves AND the bets make money
  on the 2nd half.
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
STAKE, R, T, LAT = 10.0, 300, 10, 1.0
RNG = np.random.default_rng(5)


def fee(p, n):
    return n * 0.07 * p * (1 - p)


def phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def at(series, t, max_age):
    ts = series["t"]
    i = bisect.bisect_right(ts, t) - 1
    if i < 0 or t - ts[i] > max_age:
        return None
    return i


# ------------------------------------------------------------------ loading
def load_book():
    m1 = {t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, "btc_1m_5m.json")))}
    s1 = json.load(open(os.path.join(CACHE, "btc_1s_starts.json")))
    rec = sqlite3.connect(f"file:{ROOT}/polymarket_sentinel/round_recorder.db?mode=ro", uri=True)
    ws = sqlite3.connect(f"file:{ROOT}/real_data/pm_ws/ws_ticks.db?mode=ro", uri=True)
    win, gap = {}, {}
    for r, sj in rec.execute("select round_ts, summary_json from rounds where coin='BTC'"):
        d = json.loads(sj) or {}
        if d.get("outcome_official") in ("UP", "DOWN"):
            win[int(r)] = d["outcome_official"]
        if d.get("binance_minus_chainlink_open") is not None:
            gap[int(r)] = d["binance_minus_chainlink_open"]
    ws_rounds = sorted(r for (r,) in ws.execute("select distinct round_ts from book"))
    from pm_limit_exit_test import winners as gw
    need = sorted({x for r in ws_rounds for x in (r, r - 300, r - 600, r - 900, r - 1200)} - set(win))
    old = os.getcwd()
    os.chdir(ROOT)
    try:
        win.update(gw(need))
    finally:
        os.chdir(old)
    ser = defaultdict(lambda: defaultdict(list))
    for ts, src, v in rec.execute("select ts, source, value from ticks where coin='BTC' and source in ('pm_up_bid',"
                                  "'pm_up_ask','pm_ask_depth','pm_bid_depth','pm_book_imb','binance','bn_buy_usd',"
                                  "'bn_sell_usd') order by ts"):
        ser[int(ts) // R * R][src].append((ts, v))
    rounds = {}
    for s, sr in ser.items():
        if not sr["pm_up_bid"] or not sr["pm_up_ask"]:
            continue
        bid = dict(sr["pm_up_bid"])
        rows = [(t, bid.get(t), a) for t, a in sr["pm_up_ask"]]
        rounds[s] = dict(src="recorder", up=rows, btc=sr["binance"], extra=sr)
    for s in ws_rounds:
        if s in rounds:
            continue
        up = ws.execute("select ts_recv, best_bid, best_ask from book where round_ts=? and label='UP' order by ts_recv",
                        (s,)).fetchall()
        if not up:
            continue
        btc = ws.execute("select ts_recv, price from btc where source='binance_ws' and ts_recv between ? and ? "
                         "order by ts_recv", (s - 1, s + R)).fetchall()
        tr = ws.execute("select ts_recv, label, price, size, side from trades where round_ts=? and ts_recv < ?",
                        (s, s + T)).fetchall()
        rounds[s] = dict(src="ws", up=up, btc=btc, trades=tr, down=ws.execute(
            "select ts_recv, best_bid, best_ask from book where round_ts=? and label='DOWN' order by ts_recv",
            (s,)).fetchall())
    out = []
    for s in sorted(rounds):
        if s not in win or (s - R) not in win or str(s) not in s1:
            continue
        x = rounds[s]
        sec = {o: (op, cl) for o, op, cl in s1[str(s)]}
        if 0 not in sec or T - 1 not in sec:
            continue
        upt = [r[0] for r in x["up"]]
        i = bisect.bisect_right(upt, s + T + LAT) - 1
        if i < 0 or s + T + LAT - upt[i] > 5:
            continue
        _, ub, ua = x["up"][i]
        if ua is None or ub is None:
            continue
        if x["src"] == "ws" and x["down"]:
            dt = [r[0] for r in x["down"]]
            j = bisect.bisect_right(dt, s + T + LAT) - 1
            if j < 0 or x["down"][j][2] is None:
                continue
            da, db = x["down"][j][2], x["down"][j][1]
        else:
            da, db = 1 - ub, 1 - ua
        k0 = bisect.bisect_right(upt, s + 1.5) - 1
        mid0 = None
        if k0 >= 0 and x["up"][k0][1] is not None and x["up"][k0][2] is not None:
            mid0 = (x["up"][k0][1] + x["up"][k0][2]) / 2
        mid = (ub + ua) / 2
        streak, k = 0, 1
        first = win.get(s - R)
        while win.get(s - k * R) == first and k < 12:
            streak, k = streak + 1, k + 1
        a, b = m1.get(s - R), m1.get(s - 60)
        moves = [m1[t][1] - m1[t][0] for t in range(s - 3600, s, 60) if t in m1]
        if not a or not b or len(moves) < 30:
            continue
        f = dict(prev=1 if first == "UP" else -1, prev_move=b[1] - a[0], mom10=sec[T - 1][1] - sec[0][0],
                 vel=(mid - mid0) if mid0 is not None else 0.0, sigma=float(np.std(moves)),
                 streak=(1 if first == "UP" else -1) * streak, hour=(s % 86400) / 3600)
        if x["src"] == "recorder":
            e = x["extra"]
            for key, name in (("pm_book_imb", "imb"),):
                vals = e[key]
                kk = bisect.bisect_right([t for t, _ in vals], s + T) - 1
                if kk >= 0:
                    f[name] = vals[kk][1]
            buy = sum(v for t, v in e["bn_buy_usd"] if s + T - 60 <= t <= s + T)
            sell = sum(v for t, v in e["bn_sell_usd"] if s + T - 60 <= t <= s + T)
            if buy + sell > 0:
                f["bn_flow"] = (buy - sell) / (buy + sell)
            if s in gap:
                f["gap"] = gap[s]
            dep = e["pm_ask_depth"]
            kk = bisect.bisect_right([t for t, _ in dep], s + T + LAT) - 1
            depth_up = dep[kk][1] if kk >= 0 else None
            bdep = e["pm_bid_depth"]
            kk = bisect.bisect_right([t for t, _ in bdep], s + T + LAT) - 1
            depth_down = bdep[kk][1] if kk >= 0 else None
        else:
            up_b = sum(sz * p for _, lab, p, sz, sd in x["trades"] if (lab == "UP") == (sd == "BUY"))
            dn_b = sum(sz * p for _, lab, p, sz, sd in x["trades"] if (lab == "UP") != (sd == "BUY"))
            if up_b + dn_b > 0:
                f["pm_flow"] = (up_b - dn_b) / (up_b + dn_b)
            depth_up = depth_down = None
        out.append(dict(s=s, win=win[s], prev=first, mom="UP" if f["mom10"] > 0 else "DOWN" if f["mom10"] < 0 else None,
                        ask={"UP": ua, "DOWN": da}, mid=mid, f=f, depth={"UP": depth_up, "DOWN": depth_down},
                        up=x["up"], down=x.get("down"), src=x["src"], btc=x["btc"], open_btc=sec[0][0]))
    return out


def side_path(r, side):
    """[(t, bid)] for our side after the fill."""
    t0 = r["s"] + T + LAT
    if side == "UP":
        return [(t, b) for t, b, a in r["up"] if t0 < t < r["s"] + R and b]
    if r["src"] == "ws" and r["down"]:
        return [(t, b) for t, b, a in r["down"] if t0 < t < r["s"] + R and b]
    return [(t, 1 - a) for t, b, a in r["up"] if t0 < t < r["s"] + R and a]


def p_win_path(r, side):
    """BTC win chance of our side along the round (for the emergency exit)."""
    sg = 1 if side == "UP" else -1
    sig = r["f"]["sigma"] / math.sqrt(60)
    bt = r["btc"]
    ts = [t for t, _ in bt]

    def p(t):
        i = bisect.bisect_right(ts, t) - 1
        if i < 0 or t - bt[i][0] > 10 or sig <= 0:
            return None
        return phi(sg * (bt[i][1] - r["open_btc"]) / (sig * math.sqrt(max(r["s"] + R - t, 1.0))))
    return p


# ------------------------------------------------------------------ exits
EXITS = ("CUR", "F", "G", "H", "I", "J", "K")


def exit_pnl(model, px, path, won, end, pfun=None):
    n = STAKE / px
    comm = fee(px, n)
    l30 = (STAKE + comm + 0.30 * STAKE) / n
    l45 = (STAKE + comm + 0.45 * STAKE) / n
    plan = {"CUR": [(0.5, l30), (0.5, l45)], "F": [], "G": [(0.25, l30)], "H": [(0.5, l30)],
            "I": [(0.25, l30), (0.25, l45)], "J": [], "K": [(1.0, l30)]}[model]
    filled = [False] * len(plan)
    left, cash = n, 0.0
    for t, b in path:
        for k, (frac, lp) in enumerate(plan):
            if not filled[k] and lp < 1 and b >= lp:
                q = min(left, frac * n)
                cash += q * lp
                left -= q
                filled[k] = True
        if left <= 1e-9:
            break
        rem = end - t
        if model == "CUR" and rem <= 60 and b < 0.30:
            cash += left * b - fee(b, left)
            left = 0
            break
        if model == "J" and pfun is not None:
            pw = pfun(t)
            if (rem <= 60 and b < 0.30) or (pw is not None and ((60 < rem <= 180 and pw < 0.25) or (rem <= 60 and pw < 0.35))):
                cash += left * b - fee(b, left)
                left = 0
                break
    return cash + left * (1.0 if won else 0.0) - STAKE - comm


def ci(v):
    v = np.asarray(v)
    if len(v) < 5:
        return (float("nan"), float("nan"))
    b = v[RNG.integers(0, len(v), (2000, len(v)))].mean(1)
    return np.percentile(b, 2.5), np.percentile(b, 97.5)


def max_dd(v):
    c = np.cumsum(v)
    return float((np.maximum.accumulate(np.r_[0, c])[1:] - c).max()) if len(v) else 0.0


def current_trades(book):
    """The current entry on the book: (round, side, px) for trades taken; plus counts of opportunities/skips."""
    taken, opp, no_depth = [], 0, 0
    for r in book:
        opp += 1
        side = r["prev"]
        px = r["ask"][side]
        if not 0.50 <= px <= 0.85:
            continue
        d = r["depth"][side]
        if d is not None and d < STAKE / px:
            no_depth += 1
            continue
        taken.append((r, side, px))
    return taken, opp, no_depth


def part1(book):
    taken, opp, nd = current_trades(book)
    print(f"\n1. EXITS on the current entry: {opp} opportunities, {len(taken)} trades "
          f"({nd} skipped: not enough size on the book)")
    h = len(taken) // 2
    print("   model                                     per trade (95%)           halves          per opportunity  total")
    names = {"CUR": "current: 50% at +30, 50% at +45, late exit", "F": "F hold 100% to settlement",
             "G": "G 25% at +30%, hold 75%", "H": "H 50% at +30%, hold 50%", "I": "I 25% +30, 25% +45, hold 50%",
             "J": "J hold + BTC emergency exit", "K": "K 100% at +30%"}
    res = {}
    for m in EXITS:
        v = np.array([exit_pnl(m, px, side_path(r, sd), r["win"] == sd, r["s"] + R,
                               p_win_path(r, sd) if m == "J" else None) for r, sd, px in taken])
        res[m] = v
        lo, hi = ci(v)
        print(f"   {names[m]:42s} {v.mean():+.2f}$ ({lo:+.2f} to {hi:+.2f})  {v[:h].mean():+.2f} / {v[h:].mean():+.2f}   "
              f"{v.sum() / opp:+.3f}$          {v.sum():+7.1f}$")
    return taken, res


def part2(taken, res, label):
    print(f"\n2. ENTRY PRICE SEGMENTS ({label})")
    print("   price    trades  won    break-even  settlement per trade (95%)   current exits  max drawdown (settle)")
    for lo in range(50, 85, 5):
        idx = [i for i, (r, sd, px) in enumerate(taken) if lo / 100 <= px < (lo + 5) / 100 or (lo == 80 and px == 0.85)]
        if len(idx) < 5:
            print(f"   {lo}-{lo + 5}c   {len(idx):4d}")
            continue
        won = np.mean([taken[i][0]["win"] == taken[i][1] for i in idx])
        be = np.mean([taken[i][2] * (1 + 0.07 * (1 - taken[i][2])) for i in idx])
        f, c = res["F"][idx], res["CUR"][idx]
        a, b = ci(f)
        print(f"   {lo}-{lo + 5}c   {len(idx):4d}  {won * 100:4.1f}%   {be * 100:4.1f}%      {f.mean():+.2f}$ ({a:+.2f} to {b:+.2f})"
              f"      {c.mean():+.2f}$        {max_dd(f):6.1f}$")


def part3(book):
    print("\n3. DIRECTION, settlement only, any price 3-97c (book)")
    opp = len(book)
    print("   model                              trades  won    avg price  per trade (95%)          halves         per opportunity")
    for m, lab in (("A", "A previous winner"), ("B", "B other side"), ("C", "C first 10 s of BTC"),
                   ("D", "D previous winner + first 10 s agree")):
        v, w, p = [], [], []
        for r in book:
            other = "DOWN" if r["prev"] == "UP" else "UP"
            side = {"A": r["prev"], "B": other, "C": r["mom"], "D": r["prev"] if r["mom"] == r["prev"] else None}[m]
            if side is None:
                continue
            px = r["ask"][side]
            if not 0.03 <= px <= 0.97:
                continue
            n = STAKE / px
            v.append(n * (r["win"] == side) - STAKE - fee(px, n))
            w.append(r["win"] == side)
            p.append(px)
        v = np.array(v)
        h = len(v) // 2
        a, b = ci(v)
        print(f"   {lab:34s} {len(v):5d}  {np.mean(w) * 100:4.1f}%   {np.mean(p) * 100:5.1f}c   {v.mean():+.2f}$ ({a:+.2f} to {b:+.2f})  "
              f"{v[:h].mean():+.2f} / {v[h:].mean():+.2f}    {v.sum() / opp:+.3f}$")


# ------------------------------------------------------------------ calibration
def logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def fit_logistic(X, y, l2=1.0, iters=50):
    w = np.zeros(X.shape[1])
    for _ in range(iters):
        p = 1 / (1 + np.exp(-X @ w))
        g = X.T @ (p - y) + l2 * np.r_[0, w[1:]]
        H = (X * (p * (1 - p))[:, None]).T @ X + l2 * np.diag(np.r_[0, np.ones(len(w) - 1)])
        w -= np.linalg.solve(H, g)
    return w


def scores(p, y):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return float(np.mean((p - y) ** 2)), float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def design(rows, feats):
    cols = [[logit(r["mid"]) for r in rows]]
    for f in feats:
        if f == "sigma_x":
            cols.append([logit(r["mid"]) * r["f"]["sigma"] for r in rows])
        elif f == "hour":
            cols.append([math.sin(2 * math.pi * r["f"]["hour"] / 24) for r in rows])
            cols.append([math.cos(2 * math.pi * r["f"]["hour"] / 24) for r in rows])
        else:
            cols.append([r["f"][f] for r in rows])
    return np.array(cols, dtype=float).T


def calibration(rows, label, feat_sets):
    rows = [r for r in rows if 0.02 < r["mid"] < 0.98]
    rows.sort(key=lambda r: r["s"])
    y = np.array([1.0 if r["win"] == "UP" else 0.0 for r in rows])
    p = np.array([r["mid"] for r in rows])
    b, ll = scores(p, y)
    print(f"\n4. CALIBRATION ({label}): {len(rows)} rounds; market price at 10 s: Brier {b:.4f}, log loss {ll:.4f} "
          f"(a coin flip: 0.2500 / 0.6931)")
    print("   market Up price   rounds   Up actually won")
    for lo in np.arange(0.0, 1.0, 0.1):
        k = (p >= lo) & (p < lo + 0.1)
        if k.sum() >= 10:
            print(f"   {lo * 100:3.0f}-{lo * 100 + 10:3.0f}c         {k.sum():5d}    {y[k].mean() * 100:5.1f}%  (price said {p[k].mean() * 100:4.1f}%)")
    h = len(rows) // 2
    for name, feats in feat_sets:
        sub = [i for i, r in enumerate(rows) if all((f in ("sigma_x", "hour")) or f in r["f"] for f in feats)]
        if len(sub) < 120:
            continue
        rs = [rows[i] for i in sub]
        ys = y[sub]
        hh = len(rs) // 2
        X = design(rs, feats)
        mu, sd = X[:hh].mean(0), X[:hh].std(0) + 1e-9
        mu[0], sd[0] = 0.0, 1.0                                  # keep the market's log-odds as is
        Z = np.c_[np.ones(len(X)), (X - mu) / sd]
        w = fit_logistic(Z[:hh], ys[:hh])
        pm = 1 / (1 + np.exp(-Z @ w))
        base = np.array([r["mid"] for r in rs])
        bm, lm = scores(base[hh:], ys[hh:])
        bq, lq = scores(pm[hh:], ys[hh:])
        # bets on the 2nd half when the model beats the ask by 3c+
        bets = []
        for r, q in zip(rs[hh:], pm[hh:]):
            for side, prob in (("UP", q), ("DOWN", 1 - q)):
                px = r["ask"][side] if "ask" in r else None
                if px and 0.03 <= px <= 0.97 and prob - px >= 0.03:
                    n = STAKE / px
                    bets.append(n * (r["win"] == side) - STAKE - fee(px, n))
        bets = np.array(bets)
        a, c = ci(bets) if len(bets) >= 5 else (float("nan"), float("nan"))
        useful = lq < lm and len(bets) >= 5 and bets.mean() > 0
        print(f"   market + {name:38s} 2nd half: log loss {lq:.4f} vs market {lm:.4f}, Brier {bq:.4f} vs {bm:.4f}; "
              f"bets {len(bets)}: {bets.mean() if len(bets) else float('nan'):+.2f}$ ({a:+.2f} to {c:+.2f})  {'USEFUL' if useful else ''}")


def history_rows():
    rounds = {}
    for ln in open(os.path.join(CACHE, "rounds_5m.jsonl")):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and x.get("winner") and x.get("up"):
            rounds[x["start"]] = x
    m1 = {t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, "btc_1m_5m.json")))}
    s1 = json.load(open(os.path.join(CACHE, "btc_1s_starts.json")))
    out = []
    for s in sorted(rounds):
        prev = rounds.get(s - R)
        if not prev or str(s) not in s1:
            continue
        sec = {o: (op, cl) for o, op, cl in s1[str(s)]}
        nxt = [(t, q) for t, q in rounds[s]["up"] if s + T <= t <= s + T + 60]
        a, b = m1.get(s - R), m1.get(s - 60)
        moves = [m1[t][1] - m1[t][0] for t in range(s - 3600, s, 60) if t in m1]
        if 0 not in sec or T - 1 not in sec or not nxt or not a or not b or len(moves) < 30:
            continue
        first = prev["winner"].upper()
        streak, k = 0, 1
        while rounds.get(s - k * R, {}).get("winner", "").upper() == first and k < 12:
            streak, k = streak + 1, k + 1
        q = nxt[0][1]
        f = dict(prev=1 if first == "UP" else -1, prev_move=b[1] - a[0], mom10=sec[T - 1][1] - sec[0][0], vel=0.0,
                 sigma=float(np.std(moves)), streak=(1 if first == "UP" else -1) * streak, hour=(s % 86400) / 3600)
        out.append(dict(s=s, win=rounds[s]["winner"].upper(), mid=q, ask={"UP": q + 0.01, "DOWN": 1 - q + 0.01}, f=f,
                        prev=first, px_hist=True))
    return out


def main():
    book = load_book()
    print(f"BOOK: {len(book)} BTC 5m rounds with a real order book "
          f"({sum(r['src'] == 'recorder' for r in book)} round recorder, {sum(r['src'] == 'ws' for r in book)} live recorder)")
    taken, res = part1(book)
    part2(taken, res, "real order book")
    part3(book)
    base_feats = ["prev", "prev_move", "mom10", "vel", "sigma_x", "streak", "hour"]
    calibration(book, "real order book", [
        ("previous winner only", ["prev"]),
        ("first 10 s BTC move only", ["mom10"]),
        ("all common features", base_feats),
        ("common + book imbalance + Binance flow + gap", base_feats + ["imb", "bn_flow", "gap"]),
        ("common + Polymarket aggressive flow", base_feats + ["pm_flow"]),
    ])
    hist = history_rows()
    calibration(hist, "HISTORY minute prices (coarse; price may be later than 10 s)", [
        ("previous winner only", ["prev"]),
        ("first 10 s BTC move only", ["mom10"]),
        ("all common features", ["prev", "prev_move", "mom10", "sigma_x", "streak", "hour"]),
    ])
    # history settlement segments for the current entry (cross-check, larger sample)
    ht = [(r, r["prev"], r["ask"][r["prev"]]) for r in hist if 0.50 <= r["ask"][r["prev"]] <= 0.85]
    hres = {"F": np.array([(STAKE / px) * (r["win"] == sd) - STAKE - fee(px, STAKE / px) for r, sd, px in ht])}
    hres["CUR"] = hres["F"]
    print("\n2b. ENTRY PRICE SEGMENTS, HISTORY (settlement only; 'current exits' column = settlement here)")
    part2(ht, hres, "history, settlement")


if __name__ == "__main__":
    main()
