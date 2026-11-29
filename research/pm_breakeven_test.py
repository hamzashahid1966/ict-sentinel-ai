"""
PRE-REGISTERED 2026-11-26 ~11:35 UTC, before running: does a break-even stop help the local trend rule?
Base (the local bot): previous round's winner at 50-85c, $1; sell half at +30%, the rest at +45%; in the last
60 s sell what is left if under 30c; else hold. Break-even variants add: once ARMED, if the bid falls back to
the entry price (or below), sell everything still held at that bid.
  BE@80c       armed once the side's bid reaches 80c
  BE@+20%      armed once the position is +20% on the stake
  BE@half      armed once the first half has been sold at +30%
Data A: recorder real bid/ask, entry 10 s (since 2026-11-23). Data B: minute prices, entry 30 s (~41 days).
"""
import numpy as np

from research.pm_min50_test import data_a, data_b, fee


def run(px, path, won, arm=None):
    n = 1.0 / px
    cost = 1.0 + fee(px, n)
    left, cash, half, armed = n, 0.0, False, False
    for rem, sp in path:
        if sp <= 0:
            continue
        held_cost = cost * left / n
        gain = (left * sp - fee(sp, left) - held_cost) / (held_cost / (1 + fee(px, n) / 1.0)) if held_cost else 0
        g_full = (n * sp - fee(sp, n)) - cost                      # position-level gain per $1, as in the bot
        if arm == "80c" and sp >= 0.80:
            armed = True
        if arm == "20pct" and g_full >= 0.20:
            armed = True
        if not half and g_full >= 0.30:
            sell = left / 2
            cash += sell * sp - fee(sp, sell)
            left -= sell
            half = True
            if arm == "half":
                armed = True
            continue
        if half and g_full >= 0.45:
            cash += left * sp - fee(sp, left)
            left = 0
            break
        if armed and sp <= px:
            cash += left * sp - fee(sp, left)
            left = 0
            break
        if rem <= 60 and sp < 0.30:
            cash += left * sp - fee(sp, left)
            left = 0
            break
    cash += left * (1.0 if won else 0.0)
    return cash - cost


if __name__ == "__main__":
    for name, src in (("A) real bid/ask, entry 10 s (since Nov 23)", data_a), ("B) minute prices, entry 30 s (~41 days)", data_b)):
        rows = [x for x in src() if 0.50 <= x[1] <= 0.85]
        print(f"{name}: {len(rows)} trades")
        base = None
        for label, arm in (("current rule", None), ("+ break-even at 80c", "80c"), ("+ break-even at +20%", "20pct"),
                           ("+ break-even after half sold", "half")):
            v = np.array([run(px, path, won, arm) for r, px, path, won in rows])
            w, l = v[v > 0], v[v <= 0]
            base = v.sum() if base is None else base
            print(f"   {label:30s} total {v.sum():+8.2f}$  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  "
                  f"avg win {w.mean():+.2f}  avg loss {l.mean():+.2f}  vs current {v.sum() - base:+.2f}$  (x$10 per trade: {10 * (v.sum() - base):+.2f}$)")
