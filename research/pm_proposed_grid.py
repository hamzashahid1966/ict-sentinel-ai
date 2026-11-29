"""
The user's proposed settings for the trend bots, tested on every cached Polymarket BTC round (2026-11-28).

PRE-REGISTERED before running.
  Data       5m rounds since 2026-10-11 (~13,600) and 15m rounds since 2026-08-27 (~6,600): official winner and
             Polymarket's Up price about once a minute; Binance BTCUSDT 1-second candles for the first 60 s of
             each round (research/pm_btc_1s_fetch.py) and 1-minute candles for the market filter.
  Entry      at T seconds into the round, the side chosen below, at the first Polymarket price recorded at or
             after T (within 60 s) + 1c, taker fee 0.07*p*(1-p) per share. 5m $10, 15m $20.
             LIMIT OF THE DATA: Polymarket's history has ~1 price a minute, so T = 10, 15 and 30 s mostly buy
             at the same recorded price; only the momentum window differs. Timing is checked separately on
             the live recorder's real order book (research/pm_proposed_ws.py).
  Grid       entry price  50-85c (current) | 50-65c (proposed)
             timing       10 | 15 | 30 s
             direction    A previous winner (current) | C previous winner only if BTC's move from the round
                          open to T (1-second candles) points the same way (proposed)
             take profit  first 25% | 30%;  second 40% | 45%  (resting limit sells, no fee, half each; fill when
                          the recorded price - 1c reaches the order's price)
             stop         final minute only: last 60 s, sell if under 30c (current) | dynamic: sell at any
                          time once the price is down 40% (or 50%) from the entry, plus the final-minute rule
             filter       none (current) | volatility-adjusted trend filter: skip if BTC's move over the last
                          15 min (5m) / 60 min (15m) points against the trade by more than half its usual
                          size over the previous 6 hours (the live bot's market check)
             = 288 settings per timeframe.
  Choosing   288 settings will produce a good-looking winner by luck, so the best settings are chosen on the
             FIRST half of the days and judged only on the SECOND half. The current and the proposed settings
             are reported on all the data (they were chosen by the user, not by this test).
  Day plan   on the current, proposed and best settings: stop at +$20 a day (00:00 UTC), daily loss limit none /
             -$20 / -$30 / -$40, cool-down after 3 wins or 3 losses in a row (3 rounds, then only when the
             trend agrees) on / off.
Research only: public data, places no orders.
"""
import itertools
import json
import os
from collections import defaultdict
from statistics import median

import numpy as np

CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "real_data", "pm15m")
FEE, SPREAD = 0.07, 0.01

BANDS = {"50-85": (0.50, 0.85), "50-65": (0.50, 0.65)}
TIMES = (10, 15, 30)
DIRS = ("A", "C")
TP1S = (0.25, 0.30)
TP2S = (0.40, 0.45)
STOPS = ("final", "dyn40", "dyn50")
FILTERS = ("none", "vol")
CURRENT = ("50-85", 10, "A", 0.30, 0.45, "final", "none")


def fee(p, n):
    return n * FEE * p * (1 - p)


def load(tf):
    step, n_min, stake = (300, 15, 10.0) if tf == "5m" else (900, 60, 20.0)
    rf = "rounds_5m.jsonl" if tf == "5m" else "rounds.jsonl"
    bf = "btc_1m_5m.json" if tf == "5m" else "btc_1m.json"
    rounds = {}
    for ln in open(os.path.join(CACHE, rf)):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and x.get("winner") and x.get("up"):
            rounds[x["start"]] = x
    m1 = sorted(json.load(open(os.path.join(CACHE, bf))))
    idx = {t: i for i, (t, _, _) in enumerate(m1)}
    s1 = json.load(open(os.path.join(CACHE, "btc_1s_starts.json")))
    rows = []
    for s in sorted(rounds):
        prev = rounds.get(s - step)
        sec = s1.get(str(s))
        if not prev or not sec:
            continue
        sec = {o: (op, cl) for o, op, cl in sec}
        if 0 not in sec:
            continue
        mom = {}
        for T in TIMES:
            if T - 1 in sec:
                d = sec[T - 1][1] - sec[0][0]
                mom[T] = "Up" if d > 0 else "Down" if d < 0 else None
        # volatility-adjusted trend before the round (live bot's market check)
        trend = None
        i = idx.get(s - 60)
        if i is not None and i >= n_min + 360:
            moves = [m1[j][2] - m1[j - n_min + 1][1] for j in range(i - 360, i + 1)]
            thr = 0.5 * median(abs(v) for v in moves)
            mv = moves[-1]
            trend = "Up" if mv > thr else "Down" if mv < -thr else "Flat"
        x = rounds[s]
        rows.append(dict(s=s, prev=prev["winner"], win=x["winner"], up=x["up"], mom=mom, trend=trend, end=s + step))
    return rows, step, stake


def simulate(r, side, T, band, tp1, tp2, stop, stake):
    """P&L of one trade, or None if not taken (no price / outside the band)."""
    s = r["s"]
    nxt = [(t, q) for t, q in r["up"] if s + T <= t <= s + T + 60]
    if not nxt:
        return None
    tp, q = nxt[0]
    px = (q if side == "Up" else 1 - q) + SPREAD
    if not band[0] <= px <= band[1]:
        return None
    n = stake / px
    comm = fee(px, n)
    cost = stake
    l1 = (cost + comm + tp1 * cost) / n
    l2 = (cost + comm + tp2 * cost) / n
    stop_px = {"final": None, "dyn40": 0.6 * px, "dyn50": 0.5 * px}[stop]
    left, cash, half = n, 0.0, False
    for t, qq in r["up"]:
        if t <= tp or t >= r["end"]:
            continue
        bid = (qq if side == "Up" else 1 - qq) - SPREAD
        if bid <= 0:
            continue
        if not half and bid >= l1 and l1 < 1:
            cash += (n / 2) * l1                      # resting limit sell: its price, no fee
            left -= n / 2
            half = True
        if half and left > 0 and bid >= l2 and l2 < 1:
            cash += left * l2
            left = 0
            break
        if stop_px is not None and bid <= stop_px:
            cash += left * bid - fee(bid, left)
            left = 0
            break
        if r["end"] - t <= 60 and bid < 0.30:
            cash += left * bid - fee(bid, left)
            left = 0
            break
    return cash + left * (1.0 if side == r["win"] else 0.0) - cost - comm


def run_config(rows, cfg, stake):
    band, T, d, tp1, tp2, stop, filt = cfg
    out = []
    for r in rows:
        side = r["prev"]
        if d == "C" and r["mom"].get(T) != side:
            continue
        if filt == "vol" and r["trend"] is not None and r["trend"] not in (side, "Flat"):
            continue
        v = simulate(r, side, T, BANDS[band], tp1, tp2, stop, stake)
        if v is not None:
            agree = r["trend"] == side
            out.append((r["s"], v, agree))
    return out


def day_plan(trades, step, loss=None, cool=True, target=20.0):
    days = defaultdict(float)
    day, stopped, sw, sl, watch, need = None, False, 0, 0, 0, False
    taken = []
    for s, v, agree in trades:
        d = s // 86400
        if d != day:
            day, stopped, sw, sl, watch, need = d, False, 0, 0, 0, False
        days[d] += 0.0
        if stopped or s < watch or (need and not agree):
            continue
        need = False
        days[d] += v
        taken.append(v)
        sw, sl = (sw + 1, 0) if v > 0 else (0, sl + 1)
        if cool and (sw >= 3 or sl >= 3):
            watch, need, sw, sl = s + step * 4, True, 0, 0
        if days[d] >= target or (loss is not None and days[d] <= -loss):
            stopped = True
    return np.array(taken), np.array(list(days.values()))


def name(cfg):
    band, T, d, tp1, tp2, stop, filt = cfg
    return f"{band}c {T:2d}s {d} TP {int(tp1 * 100)}/{int(tp2 * 100)} {stop:5s} {filt:4s}"


def main():
    for tf in ("5m", "15m"):
        rows, step, stake = load(tf)
        days = sorted({r["s"] // 86400 for r in rows})
        mid = days[len(days) // 2]
        print(f"\n=== {tf}: {len(rows)} rounds with 1-second BTC data, {len(days)} days; ${stake:g} a trade ===")
        res = {}
        for cfg in itertools.product(BANDS, TIMES, DIRS, TP1S, TP2S, STOPS, FILTERS):
            tr = run_config(rows, cfg, stake)
            v = np.array([x[1] for x in tr])
            a = np.array([x[1] for x in tr if x[0] // 86400 < mid])
            b = np.array([x[1] for x in tr if x[0] // 86400 >= mid])
            res[cfg] = dict(tr=tr, n=len(v), mean=v.mean() if len(v) else np.nan, a=a.mean() if len(a) else np.nan,
                            b=b.mean() if len(b) else np.nan, na=len(a), nb=len(b),
                            day=v.sum() / len(days) if len(v) else 0.0)
        pos_all = sum(1 for e in res.values() if e["mean"] > 0)
        pos_both = sum(1 for e in res.values() if e["a"] > 0 and e["b"] > 0)
        print(f"  settings that made money on all the data: {pos_all} of {len(res)}; in both halves: {pos_both}")

        def line(cfg, tag=""):
            e = res[cfg]
            return (f"    {name(cfg)}  {e['n']:5d} trades  per trade {e['mean']:+.2f}$  "
                    f"(1st half {e['a']:+.2f}, 2nd half {e['b']:+.2f})  {e['day']:+7.1f}$/day {tag}")
        print("  current settings:")
        print(line(CURRENT))
        print("  proposed settings (50-65c, previous winner + momentum, TP 25-30 / 40-45, dynamic stop, vol filter):")
        prop = [c for c in res if c[0] == "50-65" and c[2] == "C" and c[5] != "final" and c[6] == "vol"]
        pv = np.array([res[c]["mean"] for c in prop])
        print(f"    {len(prop)} versions: per trade from {pv.min():+.2f}$ to {pv.max():+.2f}$ (median {np.median(pv):+.2f}$), "
              f"money-making in both halves: {sum(1 for c in prop if res[c]['a'] > 0 and res[c]['b'] > 0)}")
        for c in sorted(prop, key=lambda c: -res[c]["mean"])[:3]:
            print(line(c))
        print("  each proposed change on its own (vs current, all data):")
        for i, (lab, alt) in enumerate((("price 50-65c", "50-65"), ("timing 15 s", 15), ("timing 30 s", 30),
                                         ("direction + momentum", "C"), ("TP1 25%", 0.25), ("TP2 40%", 0.40),
                                         ("stop -40%", "dyn40"), ("stop -50%", "dyn50"), ("vol filter", "vol"))):
            pos = {"50-65": 0, 15: 1, 30: 1, "C": 2, 0.25: 3, 0.40: 4, "dyn40": 5, "dyn50": 5, "vol": 6}[alt]
            c = list(CURRENT)
            c[pos] = alt
            e, e0 = res[tuple(c)], res[CURRENT]
            print(f"    {lab:22s} per trade {e['mean']:+.2f}$ (current {e0['mean']:+.2f}$)  halves {e['a']:+.2f} / {e['b']:+.2f}  "
                  f"trades {e['n']}")
        print("  chosen on the 1st half (min 150 trades), judged on the 2nd half:")
        ok = [c for c in res if res[c]["na"] >= 150]
        for c in sorted(ok, key=lambda c: -res[c]["a"])[:5]:
            e = res[c]
            print(f"    {name(c)}  1st half {e['a']:+.2f}$ ({e['na']})  ->  2nd half {e['b']:+.2f}$ ({e['nb']})")
        best = sorted(ok, key=lambda c: -res[c]["a"])[0]
        best_prop = sorted(prop, key=lambda c: -res[c]["a"])[0]
        print("  day plan (+$20 target):")
        for lab, c in (("current", CURRENT), ("proposed (best on 1st half)", best_prop), ("best of all on 1st half", best)):
            for loss in (None, 20.0, 30.0, 40.0):
                for cool in (True, False):
                    taken, dv = day_plan(res[c]["tr"], step, loss, cool)
                    if len(taken) == 0:
                        continue
                    print(f"    {lab:28s} loss {('none' if loss is None else f'-${loss:g}'):>5s}  cool-down {'on ' if cool else 'off'}  "
                          f"{len(taken):5d} trades  per trade {taken.mean():+.2f}$  per day {dv.mean():+6.1f}$  "
                          f"days at +$20 {np.mean(dv >= 20) * 100:3.0f}%  worst day {dv.min():+5.0f}$")


if __name__ == "__main__":
    main()
