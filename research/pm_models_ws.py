"""
Check of research/pm_four_models.py on REAL order-book prices (the live recorder, ~0.1 s resolution).

PRE-REGISTERED 2026-11-28, before running. Rounds: every 5-minute round in real_data/pm_ws/ws_ticks.db with a
known winner and a known previous winner. Momentum: BTC's first minute (Binance 1-minute candle opening at the
round start: close vs open). Entry: the best ASK of the chosen side 2 s after that candle closes (round start +
62 s), the book state no older than 10 s; taker fee; $10; held to the result. Same models A-D as the minute
test. With a few hundred rounds this can only catch a large edge or confirm the minute test's prices.
Run from the repo root: python3 research/pm_models_ws.py
"""
import bisect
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


def main():
    db = sqlite3.connect(WS, uri=True)
    rounds = [r for (r,) in db.execute("select distinct round_ts from book order by round_ts")]
    win = winners(sorted(set(rounds + [r - 300 for r in rounds])))
    btc = {t: (o, c) for t, o, c in json.load(open("real_data/pm15m/btc_1m_5m.json"))}
    rows = []
    for r in rounds:
        if r not in win or (r - 300) not in win or r not in btc:
            continue
        o, c = btc[r]
        if c == o:
            continue
        asks = {}
        for lab in ("UP", "DOWN"):
            bk = db.execute("select ts_recv, best_ask from book where round_ts=? and label=? order by ts_recv",
                            (r, lab)).fetchall()
            ts = [x[0] for x in bk]
            i = bisect.bisect_right(ts, r + 62) - 1
            if i < 0 or r + 62 - ts[i] > 10 or bk[i][1] is None:
                break
            asks[lab] = bk[i][1]
        if len(asks) < 2:
            continue
        rows.append(dict(prev=win[r - 300], mom="UP" if c > o else "DOWN", win=win[r], ask=asks))
    print(f"{len(rows)} recorded rounds usable; the side BTC moved in the first minute won "
          f"{100 * np.mean([x['mom'] == x['win'] for x in rows]):.1f}%; the previous winner won again "
          f"{100 * np.mean([x['prev'] == x['win'] for x in rows]):.1f}%")
    for m in "ABCD":
        v, px, won = [], [], []
        for x in rows:
            other = "DOWN" if x["prev"] == "UP" else "UP"
            side = {"A": x["prev"], "B": other, "C": x["prev"] if x["mom"] == x["prev"] else None, "D": x["mom"]}[m]
            if side is None:
                continue
            p = x["ask"][side]
            if not 0.03 <= p <= 0.97:
                continue
            n = STAKE / p
            v.append(n * (side == x["win"]) - STAKE - fee(p, n))
            px.append(p)
            won.append(side == x["win"])
        v = np.array(v)
        se = v.std(ddof=1) / np.sqrt(len(v))
        print(f"  {m}: {len(v):4d} trades  won {100 * np.mean(won):4.1f}%  avg ask {100 * np.mean(px):4.1f}c  "
              f"per $10 trade {v.mean():+.2f}$ (± {1.96 * se:.2f})")


if __name__ == "__main__":
    main()
