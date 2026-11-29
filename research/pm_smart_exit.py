"""
Can order flow, the order book or BTC's move tell us to leave a losing Polymarket trade early?

PRE-REGISTERED 2026-11-26, before running. Research only (reads the round recorder's database).
Base rule (the local bot): about 10 s into a BTC 5-minute round buy the previous round's winner at its best
ask if 50-85c, $1; cash out at +40% after fees; in the last 60 s sell if the bid is under 30c; else hold.
Each "smart exit" is ADDED to that rule and only fires while the trade is losing (bid below the entry price),
from 30 s after entry to 60 s before the close:
  FLOW     Binance taker flow against us: over the last 30 s, (sell - buy) / (sell + buy) <= -0.30 for an Up
           trade (+0.30 for Down), i.e. sellers clearly dominate when we hold Up.
  BOOK     Polymarket book against us: the Up token's depth imbalance (bid - ask)/(bid + ask) <= -0.50 for an
           Up trade (>= +0.50 for Down).
  BTC      BTC against us: Chainlink price on the wrong side of the round's opening price by more than $40.
  ANY2     at least two of FLOW, BOOK, BTC at the same time.
Sale at the best bid of our side, taker fee 0.07 * p * (1 - p) per share. Compared on the same trades:
total, per $1, win rate, average win, average loss, and how many trades each exit sold that would have WON.
"""

import bisect
import json
import sqlite3

import numpy as np

DB = "file:polymarket_sentinel/round_recorder.db?mode=ro"
FEE = 0.07


def fee(p, n):
    return n * FEE * p * (1 - p)


def series(db, src):
    rows = db.execute("select ts, value from ticks where coin='BTC' and source=? order by ts", (src,)).fetchall()
    return [r[0] for r in rows], [r[1] for r in rows]


def last(s, t):
    i = bisect.bisect_right(s[0], t) - 1
    return s[1][i] if i >= 0 else None


def flow(buy, sell, t, window=30):
    i0, i1 = bisect.bisect_left(buy[0], t - window), bisect.bisect_right(buy[0], t)
    b = sum(buy[1][i0:i1])
    j0, j1 = bisect.bisect_left(sell[0], t - window), bisect.bisect_right(sell[0], t)
    s = sum(sell[1][j0:j1])
    return (s - b) / (s + b) if (s + b) > 0 else 0.0


def main():
    db = sqlite3.connect(DB, uri=True)
    ask, bid = series(db, "pm_up_ask"), series(db, "pm_up_bid")
    buy, sell = series(db, "bn_buy_usd"), series(db, "bn_sell_usd")
    imb, cl = series(db, "pm_book_imb"), series(db, "chainlink_spot")
    rounds = {}
    for r, s in db.execute("select round_ts, summary_json from rounds where coin='BTC'"):
        j = json.loads(s)
        if j.get("outcome_official") in ("UP", "DOWN"):
            rounds[r] = j
    rules = ("BASE", "FLOW", "BOOK", "BTC", "ANY2")
    res = {k: [] for k in rules}
    sold_winners = {k: 0 for k in rules}
    for r in sorted(rounds):
        if (r - 300) not in rounds or r < max(ask[0][0], buy[0][0]) + 60:
            continue
        side, won = rounds[r - 300]["outcome_official"], None
        won = side == rounds[r]["outcome_official"]
        i = bisect.bisect_left(ask[0], r + 10)
        if i >= len(ask[0]) or ask[0][i] > r + 20:
            continue
        b0 = last(bid, ask[0][i])
        if b0 is None:
            continue
        px = ask[1][i] if side == "UP" else 1 - b0
        if not 0.50 <= px <= 0.85:
            continue
        open_px = rounds[r].get("chainlink_spot_open") or last(cl, r)
        n = 1.0 / px
        cost = 1.0 + fee(px, n)
        t_in = ask[0][i]
        k0, k1 = bisect.bisect_right(bid[0], t_in), bisect.bisect_left(bid[0], r + 300)
        for rule in rules:
            out = None
            for k in range(k0, k1):
                t = bid[0][k]
                a_up = last(ask, t)
                sp = bid[1][k] if side == "UP" else (1 - a_up if a_up is not None else 0)
                val = n * sp - fee(sp, n)
                if val - cost >= 0.40:
                    out = val - cost
                    break
                rem = r + 300 - t
                if rem <= 60 and 0 < sp < 0.30:
                    out = val - cost
                    break
                if rule == "BASE" or not (t - t_in >= 30 and rem > 60 and sp < px):
                    continue
                sgn = 1 if side == "UP" else -1
                f = flow(buy, sell, t)
                bi = last(imb, t)
                c = last(cl, t)
                sig_flow = sgn * f >= 0.30                       # sellers dominate vs our Up (buyers vs Down)
                sig_book = bi is not None and sgn * bi <= -0.50
                sig_btc = c is not None and open_px is not None and sgn * (c - open_px) < -40
                fire = {"FLOW": sig_flow, "BOOK": sig_book, "BTC": sig_btc,
                        "ANY2": (sig_flow + sig_book + sig_btc) >= 2}[rule]
                if fire and sp > 0:
                    out = val - cost
                    if won:
                        sold_winners[rule] += 1
                    break
            if out is None:
                out = n * (1.0 if won else 0.0) - cost
            res[rule].append(out)
    print(f"{len(res['BASE'])} trades (current rule entries, since the order-flow data starts)")
    for rule in rules:
        v = np.array(res[rule])
        w, l = v[v > 0], v[v <= 0]
        print(f"  {rule:5s} total {v.sum():+7.2f}$  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  "
              f"avg win {w.mean():+.2f}  avg loss {l.mean():+.2f}  sold trades that would have won: {sold_winners[rule]}")


if __name__ == "__main__":
    main()
