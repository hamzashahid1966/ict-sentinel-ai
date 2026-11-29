"""
PRE-REGISTERED 2026-11-26 ~11:45 UTC, before running: a stop-loss at -80% on the local trend rule.
Base (local bot): previous winner at 50-85c, $1; half at +30%, rest at +45%; last 60 s sell if under 30c; else
hold. Stop variants add: sell everything still held as soon as it is worth only 20% of what it cost
(down 80%), at the bid. Also -70% and -90% for comparison. Data A: recorder real bid/ask, entry 10 s.
Data B: minute prices, entry 30 s (~41 days).
"""
import numpy as np

from research.pm_min50_test import data_a, data_b, fee


def run(px, path, won, stop=None):
    n = 1.0 / px
    cost = 1.0 + fee(px, n)
    left, cash, half, stopped = n, 0.0, False, False
    for rem, sp in path:
        if sp <= 0:
            continue
        g_full = (n * sp - fee(sp, n)) - cost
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
        held_cost = cost * left / n
        if stop is not None and (left * sp - fee(sp, left)) <= (1 - stop) * held_cost:
            cash += left * sp - fee(sp, left)
            left, stopped = 0, True
            break
        if rem <= 60 and sp < 0.30:
            cash += left * sp - fee(sp, left)
            left = 0
            break
    cash += left * (1.0 if won else 0.0)
    return cash - cost, stopped, won


if __name__ == "__main__":
    for name, src in (("A) real bid/ask, entry 10 s (since Nov 23)", data_a), ("B) minute prices, entry 30 s (~41 days)", data_b)):
        rows = [x for x in src() if 0.50 <= x[1] <= 0.85]
        print(f"{name}: {len(rows)} trades")
        base = None
        for label, stop in (("current rule", None), ("+ stop at -70%", 0.70), ("+ stop at -80%", 0.80), ("+ stop at -90%", 0.90)):
            res = [run(px, path, won, stop) for r, px, path, won in rows]
            v = np.array([x[0] for x in res])
            stopped = sum(1 for x in res if x[1])
            stopped_win = sum(1 for x in res if x[1] and x[2])
            l = v[v <= 0]
            base = v.sum() if base is None else base
            print(f"   {label:16s} total {v.sum():+8.2f}$  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  avg loss {l.mean():+.2f}  "
                  f"stopped {stopped} (of which would have won {stopped_win})  vs current {v.sum() - base:+.2f}$  "
                  f"(x$10: {10 * (v.sum() - base):+.2f}$)")
