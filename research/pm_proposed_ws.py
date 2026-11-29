"""
The proposed settings on REAL order-book prices: the live recorder (real_data/pm_ws/ws_ticks.db, every best
bid/ask change, ~0.1 s) for the 5-minute rounds it recorded, 2026-11-26 onward.

PRE-REGISTERED 2026-11-28, before running. Entry: at T = 10 / 15 / 30 s, the best ASK of the side (book state no
older than 10 s), taker fee, $10. Direction A (previous winner) or C (previous winner only if BTC's move from the
round open to T, Binance 1-second candles, points the same way). Price band 50-85c or 50-65c. Exits on the real
best BID: resting limit sells for half at +TP1 and the rest at +TP2 (fill when the bid reaches the price, no fee);
stop final-minute only (last 60 s, bid under 30c) or dynamic (bid down 40% from the entry, plus the final rule);
else hold to the result. A few hundred rounds: only a big difference would show; it mainly checks timing.
Run from the repo root: python3 research/pm_proposed_ws.py
"""
import bisect
import itertools
import json
import os
import sqlite3
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pm_limit_exit_test import winners  # noqa: E402

WS = "file:real_data/pm_ws/ws_ticks.db?mode=ro"
STAKE = 10.0


def fee(p, n):
    return n * 0.07 * p * (1 - p)


def trade(bk, r, T, tp1, tp2, stop, won):
    ts = [x[0] for x in bk]
    i = bisect.bisect_right(ts, r + T) - 1
    if i < 0 or r + T - ts[i] > 10 or bk[i][2] is None:
        return None, None
    px = bk[i][2]
    n = STAKE / px
    comm = fee(px, n)
    l1, l2 = (STAKE + comm + tp1 * STAKE) / n, (STAKE + comm + tp2 * STAKE) / n
    stop_px = 0.6 * px if stop == "dyn40" else None
    left, cash, half = n, 0.0, False
    for t, b, _ in bk[i + 1:]:
        if t >= r + 300:
            break
        if b is None or b <= 0:
            continue
        if not half and b >= l1 and l1 < 1:
            cash += n / 2 * l1
            left -= n / 2
            half = True
        if half and left > 0 and b >= l2 and l2 < 1:
            cash += left * l2
            left = 0
            break
        if (stop_px is not None and b <= stop_px) or (r + 300 - t <= 60 and b < 0.30):
            cash += left * b - fee(b, left)
            left = 0
            break
    return px, cash + left * (1.0 if won else 0.0) - STAKE - comm


def main():
    db = sqlite3.connect(WS, uri=True)
    rounds = [r for (r,) in db.execute("select distinct round_ts from book order by round_ts")]
    win = winners(sorted(set(rounds + [r - 300 for r in rounds])))
    s1 = json.load(open("real_data/pm15m/btc_1s_starts.json"))
    data = []
    for r in rounds:
        if r not in win or r - 300 not in win or str(r) not in s1:
            continue
        side = win[r - 300]
        sec = {o: (op, cl) for o, op, cl in s1[str(r)]}
        if 0 not in sec:
            continue
        mom = {T: ("UP" if sec[T - 1][1] > sec[0][0] else "DOWN" if sec[T - 1][1] < sec[0][0] else None)
               for T in (10, 15, 30) if T - 1 in sec}
        bk = db.execute("select ts_recv, best_bid, best_ask from book where round_ts=? and label=? order by ts_recv",
                        (r, side)).fetchall()
        data.append((r, side, mom, bk, win[r] == side))
    print(f"{len(data)} recorded 5-minute rounds usable (real best bid/ask)")
    print("  band   time dir  TP     stop    trades  won   avg ask  per $10 trade (±95%)")
    for band, T, d, (tp1, tp2), stop in itertools.product(((0.50, 0.85), (0.50, 0.65)), (10, 15, 30), ("A", "C"),
                                                          ((0.30, 0.45), (0.25, 0.40)), ("final", "dyn40")):
        v, pxs, wins = [], [], []
        for r, side, mom, bk, won in data:
            if d == "C" and mom.get(T) != side:
                continue
            px, pnl = trade(bk, r, T, tp1, tp2, stop, won)
            if px is None or not band[0] <= px <= band[1]:
                continue
            v.append(pnl)
            pxs.append(px)
            wins.append(won)
        if len(v) < 10:
            continue
        v = np.array(v)
        ci = 1.96 * v.std(ddof=1) / np.sqrt(len(v))
        print(f"  {int(band[0] * 100)}-{int(band[1] * 100)}c {T:3d}s  {d}  {int(tp1 * 100)}/{int(tp2 * 100)}  {stop:6s} "
              f"{len(v):5d}  {100 * np.mean(wins):4.1f}%  {100 * np.mean(pxs):5.1f}c   {v.mean():+.2f}$ (±{ci:.2f})")


if __name__ == "__main__":
    main()
