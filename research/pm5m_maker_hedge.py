"""
Polymarket 5-minute market making WITH an inventory hedge (follow-up to research/pm5m_maker.py).

PRE-REGISTERED 2026-11-26 ~07:05 UTC, before running. Research only: reads a copy of the round
recorder's database (polymarket_sentinel/round_recorder.db); never touches the running bots.

Why: the plain maker study (research/pm5m_maker.py) fails because of adverse selection. When the price
runs one way only the bid on the losing side fills and is held to zero (-$757 over 218 one-sided rounds
in 3.5 days). Here a one-sided fill is hedged: the bot tries to complete the pair by BUYING the other
side as a taker, but only while that still locks a profit.

Rules (all four coins, every round with an official outcome):
  QUOTE   240 s before the close, 10 shares bid on Up at the best Up bid b and 10 shares bid on Down at
          d = 1 - best Up ask (the best Down bid). Makers pay no fee.
  FILL    strict (same as the plain study): the Up bid fills at the first later sample with Up ask <= b;
          the Down bid fills at the first later sample with Up bid >= 1 - d.
  HEDGE   once exactly one side has filled at price p, at every later sample check the other side's
          taker price a (Down ask = 1 - Up bid, Up ask = Up ask). If p + a + fee(a) <= 0.99, buy 10 at a
          as a taker (fee 0.07 * a * (1 - a) per share) and cancel the resting bid: the pair is locked.
  CANCEL  unfilled orders 15 s before the close; anything unpaired is held to the official result.
  GAPS    rounds with a gap > 120 s in the book between posting and cancel are skipped (as the primary).
Measured: total P&L, per $ deployed, bootstrap 95% CI over rounds; the maker rebate is reported as 0 and,
separately, at an assumed 20% of a 0.05 * p * (1 - p) taker fee on each maker fill.
PASS: total P&L > 0 and the 95% CI above 0.

Usage:  python3 -m research.pm5m_maker_hedge --db <copy of round_recorder.db>
"""

import argparse
import bisect
import json
import sqlite3

import numpy as np

SHARES, POST_BEFORE, CANCEL_BEFORE, MAX_GAP = 10.0, 240, 15, 120.0
TAKER_FEE, LOCK_MAX = 0.07, 0.99


def fee(p):
    return TAKER_FEE * p * (1 - p)


def load(db_path):
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    books = {}
    for coin in ("BTC", "ETH", "SOL", "XRP"):
        def series(src):
            rows = db.execute("select ts, value from ticks where coin=? and source=? order by ts", (coin, src)).fetchall()
            return [r[0] for r in rows], [r[1] for r in rows]
        books[coin] = (series("pm_up_bid"), series("pm_up_ask"))
    rounds = []
    for coin, r, s in db.execute("select coin, round_ts, summary_json from rounds"):
        o = json.loads(s).get("outcome_official")
        if o in ("UP", "DOWN") and coin in books:
            rounds.append((coin, r, o))
    return books, sorted(rounds)


def simulate_round(book, r, outcome, hedge=True):
    (bt, bv), (at, av) = book
    t_post, t_cancel = r + 300 - POST_BEFORE, r + 300 - CANCEL_BEFORE
    ib, ia = bisect.bisect_right(bt, t_post) - 1, bisect.bisect_right(at, t_post) - 1
    if ib < 0 or ia < 0 or t_post - bt[ib] > 3 or t_post - at[ia] > 3:
        return None
    b, d = bv[ib], 1.0 - av[ia]
    if not (0 < b < 1 and 0 < d < 1):
        return None
    times = sorted(set(bt[bisect.bisect_right(bt, t_post):bisect.bisect_right(bt, t_cancel)]) |
                   set(at[bisect.bisect_right(at, t_post):bisect.bisect_right(at, t_cancel)]))
    if not times or max(np.diff([t_post] + times + [t_cancel])) > MAX_GAP:
        return None
    up_px = down_px = None                                   # our fill prices (maker or hedge)
    up_maker = down_maker = False
    hedge_fee = 0.0
    for t in times:
        ub = bv[bisect.bisect_right(bt, t) - 1]
        ua = av[bisect.bisect_right(at, t) - 1]
        if up_px is None and ua <= b:
            up_px, up_maker = b, True
        if down_px is None and ub >= 1 - d:
            down_px, down_maker = d, True
        if hedge and (up_px is None) != (down_px is None):
            if up_px is not None:                            # holding Up: buy Down at its ask
                a = 1 - ub
                if up_px + a + fee(a) <= LOCK_MAX:
                    down_px, hedge_fee = a, fee(a) * SHARES
            else:                                            # holding Down: buy Up at its ask
                a = ua
                if down_px + a + fee(a) <= LOCK_MAX:
                    up_px, hedge_fee = a, fee(a) * SHARES
        if up_px is not None and down_px is not None:
            break
    pnl, deployed, maker_vol = -hedge_fee, 0.0, 0.0
    for px, side, maker in ((up_px, "UP", up_maker), (down_px, "DOWN", down_maker)):
        if px is None:
            continue
        pnl += SHARES * ((1.0 if outcome == side else 0.0) - px)
        deployed += SHARES * px
        if maker:
            maker_vol += SHARES * 0.05 * px * (1 - px)
    kind = "pair" if (up_px is not None and down_px is not None) else ("one" if (up_px or down_px) else "none")
    hedged = kind == "pair" and not (up_maker and down_maker)
    return {"pnl": pnl, "deployed": deployed, "kind": kind, "hedged": hedged, "rebate20": 0.20 * maker_vol}


def run(db_path):
    books, rounds = load(db_path)
    out = {}
    for label, hedge in (("plain maker (no hedge)", False), ("maker + hedge", True)):
        res = [x for x in (simulate_round(books[c], r, o, hedge) for c, r, o in rounds) if x]
        pnl = np.array([x["pnl"] for x in res])
        rng = np.random.default_rng(0)
        boots = [pnl[rng.integers(0, len(pnl), len(pnl))].sum() for _ in range(2000)]
        dep = sum(x["deployed"] for x in res)
        reb = sum(x["rebate20"] for x in res)
        kinds = {k: [x["pnl"] for x in res if x["kind"] == k] for k in ("pair", "one", "none")}
        out[label] = res
        print(f"{label}: {len(res)} rounds | P&L {pnl.sum():+.2f}$ ({100 * pnl.sum() / dep:+.1f}% per $) "
              f"95% CI ({np.percentile(boots, 2.5):+.2f}, {np.percentile(boots, 97.5):+.2f}) | with 20% rebate "
              f"{pnl.sum() + reb:+.2f}$")
        print(f"   pairs {len(kinds['pair'])} ({sum(kinds['pair']):+.2f}$, of which hedged "
              f"{sum(1 for x in res if x['hedged'])}) | one side {len(kinds['one'])} ({sum(kinds['one']):+.2f}$) | "
              f"no fill {len(kinds['none'])}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    run(ap.parse_args().db)
