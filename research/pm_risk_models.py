"""
Price-to-beat indicators and five exit models for the trend rule (2026-11-28, user's pasted plan).

PRE-REGISTERED before running.
Entry (all models): the current local rule. Previous round's winner, 10 s into the 5-minute round, 50-85c, $10,
resting limit sells for half at +30% and the rest at +45% (no fee). Models differ only in how a losing trade is
cut. Sales by a model are at the bid with the taker fee.

Win chance from BTC (the "fair" probability of our side): BTC's distance from the round's opening price, against
how far BTC usually moves in the time left:  P = Phi( distance / (sigma * sqrt(seconds left)) ),
sigma = standard deviation of BTC's 1-minute moves over the previous hour / sqrt(60), in $ per sqrt(second).
Distance is measured in Binance prices (BTC now minus BTC at the round's open), the same units on both sides.

Exit models:
  A  original: in the last 60 s sell what is left if the bid is under 30c
  B  fixed stop: sell once the bid is 30% below the entry price (plus A's last-minute rule)
  C  fixed stop: sell once the bid is 50% below the entry price (plus A)
  D  time-based stop: allowed drop shrinks with time left: more than 4 min: none; 3-4 min: 60%; 2-3 min: 50%;
     1-2 min: 40%; last 60 s: 30% (plus A)
  E  BTC-based: sell when the win chance from BTC is too low for the time left: 3 to 1 min left and P < 25%,
     or last 60 s and P < 35% (plus A). Thresholds are set here, not fitted.
Metrics: losing trades (bid down 30% at some point) that recovered and won; winning trades that dipped 30 / 40 /
50% first; per stop model, how many stop-outs would have won if held (profit prevented), how many would have lost
(saved), and the money saved overall versus holding.
Entry check: the win chance from BTC at entry versus the price paid (edge = P - price); profit by edge group.
Data: REAL BOOK = round recorder BTC rounds (best bid/ask every ~2 s, Binance BTC every ~2-6 s); HISTORY = all
cached 5m rounds (Polymarket ~1 price a minute, BTC 1-minute closes: coarse, stops fire late).
Research only: public data, places no orders.
"""
import bisect
import json
import math
import os
import sqlite3
from collections import defaultdict

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "real_data", "pm15m")
FEE, SPREAD, T, STAKE, ROUND = 0.07, 0.01, 10, 10.0, 300
MODELS = "ABCDE"


def fee(p, n):
    return n * FEE * p * (1 - p)


def phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def win_chance(dist, sigma, left):
    if sigma <= 0:
        return 0.5
    return phi(dist / (sigma * math.sqrt(max(left, 1.0))))


def sigma_at(m1, s):
    moves = [m1[t][1] - m1[t][0] for t in range(s - 3600, s, 60) if t in m1]
    return float(np.std(moves)) / math.sqrt(60) if len(moves) >= 30 else 0.0


def stop_hit(model, bid, px, left, p_win):
    if left <= 60 and bid < 0.30:
        return True                                     # A's rule, shared by all
    drop = 1 - bid / px
    if model == "B":
        return drop >= 0.30
    if model == "C":
        return drop >= 0.50
    if model == "D":
        lim = None if left > 240 else 0.60 if left > 180 else 0.50 if left > 120 else 0.40 if left > 60 else 0.30
        return lim is not None and drop >= lim
    if model == "E":
        return p_win is not None and ((60 < left <= 180 and p_win < 0.25) or (left <= 60 and p_win < 0.35))
    return False


def simulate(model, px, path, won, end):
    """path = [(t, bid, p_win)] after entry. Returns dict with P&L and stop info."""
    n = STAKE / px
    comm = fee(px, n)
    l1, l2 = (STAKE + comm + 0.30 * STAKE) / n, (STAKE + comm + 0.45 * STAKE) / n
    left, cash, half = n, 0.0, False
    stop = None
    for t, b, pw in path:
        if b is None or b <= 0:
            continue
        if not half and b >= l1:
            cash += n / 2 * l1
            left -= n / 2
            half = True
        if half and left > 0 and b >= l2:
            cash += left * l2
            left = 0
            break
        if stop_hit(model, b, px, end - t, pw):
            proceeds = left * b - fee(b, left)
            held = left * (1.0 if won else 0.0)
            stop = dict(saved=proceeds - held, would_win=won, last_minute=end - t <= 60 and b < 0.30)
            cash += proceeds
            left = 0
            break
    return dict(pnl=cash + left * (1.0 if won else 0.0) - STAKE - comm, stop=stop)


def load_real():
    rec = sqlite3.connect(f"file:{ROOT}/polymarket_sentinel/round_recorder.db?mode=ro", uri=True)
    win = {}
    for r, sj in rec.execute("select round_ts, summary_json from rounds where coin='BTC'"):
        o = (json.loads(sj) or {}).get("outcome_official")
        if o in ("UP", "DOWN"):
            win[int(r)] = "Up" if o == "UP" else "Down"
    ser = defaultdict(lambda: defaultdict(list))
    for ts, src, v in rec.execute("select ts, source, value from ticks where coin='BTC' and source in "
                                  "('pm_up_bid','pm_up_ask','binance') order by ts"):
        ser[int(ts) // ROUND * ROUND][src].append((ts, v))
    return win, ser


def real_trades(m1, s1):
    win, ser = load_real()
    out = []
    for s in sorted(ser):
        side = win.get(s - ROUND)
        sr = ser[s]
        if side is None or s not in win or not sr["pm_up_ask"] or not sr["pm_up_bid"] or str(s) not in s1:
            continue
        sec = {o: (op, cl) for o, op, cl in s1[str(s)]}
        if 0 not in sec or T - 1 not in sec:
            continue
        open_px = sec[0][0]
        asks, bids = sr["pm_up_ask"], sr["pm_up_bid"]
        i = bisect.bisect_right([t for t, _ in asks], s + T) - 1
        j = bisect.bisect_right([t for t, _ in bids], s + T) - 1
        if i < 0 or j < 0 or s + T - asks[i][0] > 5 or bids[j][1] is None or asks[i][1] is None:
            continue
        px = asks[i][1] if side == "Up" else 1 - bids[j][1]
        if not 0.50 <= px <= 0.85:
            continue
        sg = 1 if side == "Up" else -1
        sigma = sigma_at(m1, s)
        bn = sr["binance"]
        bts = [t for t, _ in bn]

        def p_at(t):
            k = bisect.bisect_right(bts, t) - 1
            if k < 0 or t - bn[k][0] > 10:
                return None
            return win_chance(sg * (bn[k][1] - open_px), sigma, s + ROUND - t)
        src = bids if side == "Up" else asks
        path = [(t, (v if side == "Up" else (1 - v if v is not None else None)), p_at(t)) for t, v in src
                if s + T < t < s + ROUND]
        p0 = win_chance(sg * (sec[T - 1][1] - open_px), sigma, ROUND - T)
        out.append(dict(s=s, px=px, won=win[s] == side, path=path, p0=p0, end=s + ROUND))
    return out


def history_trades(m1, s1):
    rounds = {}
    for ln in open(os.path.join(CACHE, "rounds_5m.jsonl")):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and x.get("winner") and x.get("up"):
            rounds[x["start"]] = x
    out = []
    for s in sorted(rounds):
        prev = rounds.get(s - ROUND)
        if not prev or str(s) not in s1:
            continue
        side, x = prev["winner"], rounds[s]
        sec = {o: (op, cl) for o, op, cl in s1[str(s)]}
        if 0 not in sec or T - 1 not in sec:
            continue
        nxt = [(t, q) for t, q in x["up"] if s + T <= t <= s + T + 60]
        if not nxt:
            continue
        tp, q = nxt[0]
        px = (q if side == "Up" else 1 - q) + SPREAD
        if not 0.50 <= px <= 0.85:
            continue
        open_px, sg, sigma = sec[0][0], (1 if side == "Up" else -1), sigma_at(m1, s)

        def p_at(t):
            c = m1.get(int(t) // 60 * 60 - 60)            # last 1-minute candle closed before t
            return None if not c else win_chance(sg * (c[1] - open_px), sigma, s + ROUND - t)
        path = [(t, (qq if side == "Up" else 1 - qq) - SPREAD, p_at(t)) for t, qq in x["up"] if tp < t < s + ROUND]
        p0 = win_chance(sg * (sec[T - 1][1] - open_px), sigma, ROUND - T)
        out.append(dict(s=s, px=px, won=x["winner"] == side, path=path, p0=p0, end=s + ROUND))
    return out


def report(rows, label):
    rows.sort(key=lambda r: r["s"])
    h = len(rows) // 2
    print(f"\n=== {label}: {len(rows)} trades ===")
    # dips and recoveries (bid relative to the entry price)
    def low(r):
        return min((b for _, b, _ in r["path"] if b), default=r["px"]) / r["px"]
    winners = [r for r in rows if r["won"]]
    losers_dip = [r for r in rows if low(r) <= 0.70]
    print(f"  trades that were down 30% at some point: {len(losers_dip)}; of them {np.mean([r['won'] for r in losers_dip]) * 100:.1f}% "
          f"recovered and won the round")
    for d in (0.30, 0.40, 0.50):
        print(f"  winning trades that first dipped {int(d * 100)}% or more: {np.mean([low(r) <= 1 - d for r in winners]) * 100:.1f}%")
    print("  model  per $10 trade (halves)        stop-outs  would have WON  would have lost  money saved vs holding")
    base = None
    for m in MODELS:
        res = [simulate(m, r["px"], r["path"], r["won"], r["end"]) for r in rows]
        v = np.array([x["pnl"] for x in res])
        st = [x["stop"] for x in res if x["stop"] and not (m != "A" and x["stop"]["last_minute"] and False)]
        own = [x for x in st]
        ww = sum(1 for x in own if x["would_win"])
        saved = sum(x["saved"] for x in own)
        if base is None:
            base = v
        print(f"    {m}    {v.mean():+.2f}$ ({v[:h].mean():+.2f} / {v[h:].mean():+.2f})   {len(own):5d}      {ww:5d}          "
              f"{len(own) - ww:5d}          {saved:+8.2f}$   vs A {v.sum() - base.sum():+8.2f}$")
    # entry: win chance from BTC vs price paid
    print("  entry check: win chance from BTC at 10 s minus the price paid")
    edges = np.array([r["p0"] - r["px"] for r in rows])
    held = np.array([(STAKE / r["px"]) * r["won"] - STAKE - fee(r["px"], STAKE / r["px"]) for r in rows])
    real = np.array([simulate("A", r["px"], r["path"], r["won"], r["end"])["pnl"] for r in rows])
    print(f"    average win chance {np.mean([r['p0'] for r in rows]) * 100:.1f}% vs average price {np.mean([r['px'] for r in rows]) * 100:.1f}c "
          f"vs actually won {np.mean([r['won'] for r in rows]) * 100:.1f}%")
    for lo, hi, lab in ((-1, -0.15, "price 15c+ above the chance"), (-0.15, -0.05, "5-15c above"),
                        (-0.05, 0.05, "within 5c"), (0.05, 1, "chance 5c+ above the price")):
        k = (edges > lo) & (edges <= hi)
        if k.sum() < 10:
            continue
        ka, kb = k.copy(), k.copy()
        ka[h:], kb[:h] = False, False
        print(f"    {lab:28s} {k.sum():5d} trades  won {np.mean([r['won'] for r, z in zip(rows, k) if z]) * 100:4.1f}%  "
              f"per trade {real[k].mean():+.2f}$ (halves {real[ka].mean() if ka.any() else float('nan'):+.2f} / "
              f"{real[kb].mean() if kb.any() else float('nan'):+.2f}), held {held[k].mean():+.2f}$")


def main():
    m1 = {t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, "btc_1m_5m.json")))}
    s1 = json.load(open(os.path.join(CACHE, "btc_1s_starts.json")))
    report(real_trades(m1, s1), "REAL BOOK (round recorder, BTC 5m)")
    report(history_trades(m1, s1), "HISTORY 5m (minute prices; stops fire late)")


if __name__ == "__main__":
    main()
