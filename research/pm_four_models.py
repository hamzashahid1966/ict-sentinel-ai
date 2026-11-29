"""
Four simple models on Polymarket's BTC Up/Down rounds (5-minute and 15-minute), 2026-11-28.

PRE-REGISTERED before running.
  Data     every cached round (real_data/pm15m: 5m ~12,700+ rounds from 2026-10-11, 15m ~6,400+ rounds from
           2026-08-27; research/pm_models_topup.py brings them up to date): the official winner and the Up
           price minute by minute (Polymarket last-trade prices), plus Binance BTCUSDT 1-minute candles.
  Moment   all four models decide at the same time T into the round (main: T = 60 s on 5m, 180 s on 15m)
           and buy at the first Polymarket price recorded at or after T (within 60 s) + 1c spread, taker fee
           0.07 * p * (1 - p) per share. $10 a trade. Held to the result (main), and also with the local
           bot's exits (half at +30%, the rest at +45%, last 60 s under 30c sells).
  Momentum BTC's move from the round's open to T: open of the first 1-minute candle -> close of the candle
           ending at T. Up if positive, down if negative (no trade when exactly flat).
  Models   A  buy the previous round's winner
           B  buy the side that lost the previous round
           C  buy the previous winner only when the momentum points the same way (else no trade)
           D  buy the momentum side, ignoring the previous round
  Rounds   the same rounds for every model: previous winner known, price at T known, momentum not flat,
           price of the side bought between 3c and 97c. Second view: only trades priced 50-85c (the live band).
  Checks   (1) profit per trade, 95% interval from resampling whole days; (2) profit in both halves of the
           data; (3) better than buying a random side on the same rounds (2000 shuffles, one-sided p < 0.05).
           A model PASSES only with all three. 4 models x 2 timeframes x 2 views = 16 tries, so one pass by
           luck would not be surprising; a real edge should pass on both timeframes.
  Robust   main table repeated at other decision times (5m: 120 s, 180 s; 15m: 60 s, 360 s).
  Fix      the first run priced trades at the last price at or before T. Polymarket's history has about one
           point a minute, so that price was ~40 s old (98% older than 10 s) and did not yet include the move
           BTC had just made: C and D showed +$2.50 a trade. That was a leak, so trades now use the first price
           after T. C and D are also checked on the live recorder's real best asks (research/pm_models_ws.py).
Research only: public data, places no orders.
"""
import json
import os
from collections import defaultdict

import numpy as np

CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "real_data", "pm15m")
STAKE, FEE, SPREAD = 10.0, 0.07, 0.01
RNG = np.random.default_rng(11)


def fee(p, n):
    return n * FEE * p * (1 - p)


def price_at(hist, t):
    p = None
    for ts, px in hist:
        if ts > t:
            break
        p = px
    return p


def hold(px, won):
    n = STAKE / px
    return n * (1.0 if won else 0.0) - STAKE - fee(px, n)


def exits(px, path, won):
    """Local bot exits after buying at px; path = [(seconds_left, sell_price)]."""
    n = STAKE / px
    cost = STAKE + fee(px, n)
    left, cash, half = n, 0.0, False
    for rem, sp in path:
        if sp <= 0:
            continue
        if not half and (n * sp - fee(sp, n)) - cost >= 0.30 * STAKE:
            s = left / 2
            cash += s * sp - fee(sp, s)
            left -= s
            half = True
        elif half and (left * sp - fee(sp, left)) - cost / 2 >= 0.45 * STAKE / 2:
            cash += left * sp - fee(sp, left)
            left = 0
            break
        if rem <= 60 and sp < 0.30 and left > 0:
            cash += left * sp - fee(sp, left)
            left = 0
            break
    return cash + left * (1.0 if won else 0.0) - cost


def load(tf):
    step = 300 if tf == "5m" else 900
    rf = "rounds_5m.jsonl" if tf == "5m" else "rounds.jsonl"
    bf = "btc_1m_5m.json" if tf == "5m" else "btc_1m.json"
    rounds = {}
    for ln in open(os.path.join(CACHE, rf)):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and x.get("winner") and len(x.get("up", [])) >= 1:
            rounds[x["start"]] = x
    btc = {t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, bf)))}
    return rounds, btc, step


def build(rounds, btc, step, T):
    """One row per usable round: prices of both sides at T, momentum, previous winner, both sides' paths."""
    rows = []
    for s in sorted(rounds):
        prev = rounds.get(s - step)
        first, last = btc.get(s), btc.get(s + T - 60)
        if not prev or not first or not last:
            continue
        mv = last[1] - first[0]
        if mv == 0:
            continue
        x = rounds[s]
        # The first recorded price AFTER the momentum is known (within 60 s). Not the last price before T:
        # Polymarket's history has ~1 point a minute, so that price is ~40 s old and does not yet show the
        # move BTC just made (the first run did this and C/D looked like +$2.50 a trade: a data leak).
        nxt = [(t, q) for t, q in x["up"] if s + T <= t <= s + T + 60]
        if not nxt:
            continue
        tp, p = nxt[0]
        rows.append(dict(s=s, prev=prev["winner"], mom="Up" if mv > 0 else "Down", win=x["winner"], p_up=p,
                         hist=[(t, q) for t, q in x["up"] if tp < t < s + step], end=s + step))
    return rows


def side_for(model, r):
    other = "Down" if r["prev"] == "Up" else "Up"
    if model == "A":
        return r["prev"]
    if model == "B":
        return other
    if model == "C":
        return r["prev"] if r["mom"] == r["prev"] else None
    if model == "D":
        return r["mom"]
    raise ValueError(model)


def entry(r, side):
    return (r["p_up"] if side == "Up" else 1 - r["p_up"]) + SPREAD


def outcome(r, side, with_exits=False):
    px = entry(r, side)
    won = side == r["win"]
    if not with_exits:
        return hold(px, won)
    path = [(r["end"] - t, (q if side == "Up" else 1 - q) - SPREAD) for t, q in r["hist"]]
    return exits(px, path, won)


def day_ci(days, vals):
    by = defaultdict(list)
    for d, v in zip(days, vals):
        by[d].append(v)
    keys = list(by)
    sums = np.array([sum(by[k]) for k in keys])
    cnts = np.array([len(by[k]) for k in keys])
    idx = RNG.integers(0, len(keys), size=(2000, len(keys)))
    boots = sums[idx].sum(1) / cnts[idx].sum(1)
    return np.percentile(boots, 2.5), np.percentile(boots, 97.5)


def evaluate(rows, model, band=None):
    take = []
    for r in rows:
        side = side_for(model, r)
        if side is None:
            continue
        px = entry(r, side)
        if not 0.03 <= px <= 0.97:
            continue
        if band and not band[0] <= px <= band[1]:
            continue
        take.append((r, side))
    if len(take) < 30:
        return None
    v = np.array([outcome(r, sd) for r, sd in take])
    ve = np.array([outcome(r, sd, True) for r, sd in take])
    days = [r["s"] // 86400 for r, _ in take]
    lo, hi = day_ci(days, v)
    h = len(v) // 2
    # random side on the same rounds (same band filter applied to the side actually bought)
    def other_side(r, sd):
        s2 = "Down" if sd == "Up" else "Up"
        px2 = entry(r, s2)
        return hold(px2, s2 == r["win"]) if 0.03 <= px2 <= 0.97 else 0.0
    alt = np.array([other_side(r, sd) for r, sd in take])
    flips = RNG.random((2000, len(take))) < 0.5
    sims = np.where(flips, v, alt).mean(1)
    p = float(np.mean(sims >= v.mean()))
    n_days = (take[-1][0]["s"] - take[0][0]["s"]) / 86400 or 1
    won = np.mean([sd == r["win"] for r, sd in take])
    avg_px = np.mean([entry(r, sd) for r, sd in take])
    ok = lo > 0 and v[:h].mean() > 0 and v[h:].mean() > 0 and p < 0.05
    return dict(n=len(take), won=won, px=avg_px, mean=v.mean(), lo=lo, hi=hi, h1=v[:h].mean(), h2=v[h:].mean(),
                p=p, per_day=v.sum() / n_days, exits=ve.mean(), exits_day=ve.sum() / n_days, ok=ok)


def table(rows, band, label):
    print(f"  {label}")
    print("    model  trades   won  avg price  per $10 trade (95% CI)     halves          vs random  per day | with exits")
    for m in "ABCD":
        e = evaluate(rows, m, band)
        if e is None:
            print(f"    {m}      too few trades")
            continue
        print(f"    {m}    {e['n']:6d}  {e['won'] * 100:4.1f}%   {e['px'] * 100:5.1f}c   {e['mean']:+.2f}$ ({e['lo']:+.2f} to {e['hi']:+.2f})  "
              f"{e['h1']:+.2f} / {e['h2']:+.2f}   p={e['p']:.2f}   {e['per_day']:+7.1f}$ | {e['exits']:+.2f}$ ({e['exits_day']:+.1f}$/day)"
              f"  {'PASS' if e['ok'] else ''}")


def main():
    for tf, T, others in (("5m", 60, (120, 180)), ("15m", 180, (60, 360))):
        rounds, btc, step = load(tf)
        rows = build(rounds, btc, step, T)
        first, last = rows[0]["s"], rows[-1]["s"]
        print(f"\n=== {tf}: {len(rounds)} rounds cached, {len(rows)} usable, {(last - first) / 86400:.0f} days; decide at {T} s ===")
        prev_cont = np.mean([r["prev"] == r["win"] for r in rows])
        mom_cont = np.mean([r["mom"] == r["win"] for r in rows])
        print(f"  how often the previous winner won again: {prev_cont * 100:.1f}%   "
              f"how often the side BTC was moving at {T} s won: {mom_cont * 100:.1f}%")
        table(rows, None, "all prices 3-97c")
        table(rows, (0.50, 0.85), "only trades priced 50-85c (the live band)")
        for T2 in others:
            rows2 = build(rounds, btc, step, T2)
            res = []
            for m in "ABCD":
                e = evaluate(rows2, m, None)
                res.append(f"{m} {e['mean']:+.2f}$ ({e['won'] * 100:.0f}% won @ {e['px'] * 100:.0f}c)" if e else f"{m} -")
            print(f"  decide at {T2:3d} s, all prices: " + "   ".join(res))


if __name__ == "__main__":
    main()
