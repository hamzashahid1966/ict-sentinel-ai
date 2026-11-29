"""
PRE-REGISTERED 2026-11-27, before running: a -50% stop-loss on the 15-minute trend bots.
Data: Polymarket 15-minute BTC rounds (~60 days, minute prices from research/pm15m.py cache), +1c spread on
buys, sales at price - 1c, taker fee 0.07*p*(1-p) per share. Entry at 30 s (the minute data is too coarse for
10 s). Each rule with and without the stop (sell everything still held once it is worth half of what it cost):
  LOCAL   previous winner at 50-85c; half at +30%, rest at +45%; last 60 s sell if under 30c; else hold
  ONLINE  previous winner up to 65c; sell all at +40%; else hold
Also -60% and -40% for comparison.
"""
import json

import numpy as np

from research import pm15m as pm
from research.pm_min50_test import fee

STEP = 900


def load():
    rounds = {}
    for ln in open(pm.ROUNDS):
        try:
            x = json.loads(ln)
        except Exception:
            continue
        if not x.get("missing") and len(x.get("up", [])) >= 3:
            rounds[x["start"]] = x
    return rounds


def run(rounds, rule, stop):
    out = []
    for s in sorted(rounds):
        prev = rounds.get(s - STEP)
        if not prev:
            continue
        side, x = prev["winner"], rounds[s]
        p = pm.price_at(x["up"], s + 30)
        if p is None:
            continue
        px = (p if side == "Up" else 1 - p) + 0.01
        lo, hi = (0.50, 0.85) if rule == "LOCAL" else (0.0, 0.65)
        if not lo <= px <= hi:
            continue
        n = 1 / px
        cost = 1 + fee(px, n)
        won = side == x["winner"]
        left, cash, half = n, 0.0, False
        for t, q in x["up"]:
            if not (s + 30 < t < s + STEP):
                continue
            sp = (q if side == "Up" else 1 - q) - 0.01
            if sp <= 0:
                continue
            rem = s + STEP - t
            g_full = (n * sp - fee(sp, n)) - cost
            held_cost = cost * left / n
            if stop is not None and (left * sp - fee(sp, left)) <= (1 - stop) * held_cost:
                cash += left * sp - fee(sp, left)
                left = 0
                break
            if rule == "LOCAL":
                if not half and g_full >= 0.30:
                    sell = left / 2
                    cash += sell * sp - fee(sp, sell)
                    left -= sell
                    half = True
                    continue
                if half and g_full >= 0.45:
                    cash += left * sp - fee(sp, left)
                    left = 0
                    break
                if rem <= 60 and sp < 0.30:
                    cash += left * sp - fee(sp, left)
                    left = 0
                    break
            else:
                if g_full >= 0.40:
                    cash += n * sp - fee(sp, n)
                    left = 0
                    break
        cash += left * (1.0 if won else 0.0)
        out.append(cash - cost)
    return np.array(out)


if __name__ == "__main__":
    rounds = load()
    for rule, stake in (("LOCAL", 20), ("ONLINE", 20)):
        base = None
        print(f"{rule} 15-minute rule (x${stake} per trade):")
        for label, stop in (("no stop (now)", None), ("stop -40%", 0.40), ("stop -50%", 0.50), ("stop -60%", 0.60)):
            v = run(rounds, rule, stop)
            base = v.sum() if base is None else base
            l = v[v <= 0]
            h = len(v) // 2
            print(f"   {label:14s} {len(v):5d} trades  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  avg loss {l.mean():+.2f}  "
                  f"halves {v[:h].mean():+.4f}/{v[h:].mean():+.4f}  vs now: {stake * (v.sum() - base):+8.2f}$ over ~60 days")
