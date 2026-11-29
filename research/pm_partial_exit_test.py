"""
PRE-REGISTERED 2026-11-26 ~10:35 UTC, before running: does selling in parts help the user's trend rule?
Entry as the local bot: previous round's winner at 50-85c, $1 (scale x10 for the $10 bot).
Exits compared on the same entries (sale at the side's bid, taker fee 0.07*p*(1-p) per share):
  NOW      sell all at +40% on the stake; last 60 s sell if under 30c; else hold (the local bot)
  HOLD     hold everything to the result
  HALF30+60  sell half the shares when the position is +30%, the rest at +60%; last-60 s <30c rule on what
             is left; else hold
  HALF30+45  sell half at +30%, the rest at +45%; same otherwise
  HALF30+HOLD sell half at +30%, hold the rest to the result
Data A: recorder real bid/ask, entry 10 s (since 2026-11-23). Data B: minute prices, entry 30 s (~41 days).
"""
import numpy as np

from research.pm_min50_test import data_a, data_b, fee


def run(px, path, won, first=None, second=None, late=True):
    n = 1.0 / px
    cost = 1.0 + fee(px, n)
    left, cash, step = n, 0.0, 0
    for rem, sp in path:
        if sp <= 0:
            continue
        gain = (n * sp - fee(sp, n)) - cost                  # profit if everything were sold now
        if first is not None and step == 0 and gain >= first:
            sell = n / 2
            cash += sell * sp - fee(sp, sell)
            left -= sell
            step = 1
            continue
        target = second if step == 1 else (0.40 if first is None else None)
        if target is not None and gain >= target:
            cash += left * sp - fee(sp, left)
            left = 0
            break
        if late and rem <= 60 and sp < 0.30:
            cash += left * sp - fee(sp, left)
            left = 0
            break
    cash += left * (1.0 if won else 0.0)
    return cash - cost


RULES = {"NOW (all at +40%)": dict(), "HOLD": dict(first=None, second=None, late=False, hold=True),
         "HALF at +30%, rest at +60%": dict(first=0.30, second=0.60),
         "HALF at +30%, rest at +45%": dict(first=0.30, second=0.45),
         "HALF at +30%, rest held": dict(first=0.30, second=None)}

if __name__ == "__main__":
    for name, src in (("A) real bid/ask, entry 10 s (since Nov 23)", data_a), ("B) minute prices, entry 30 s (~41 days)", data_b)):
        rows = [x for x in src() if 0.50 <= x[1] <= 0.85]
        print(f"{name}: {len(rows)} trades")
        for label, kw in RULES.items():
            if kw.get("hold"):
                v = np.array([(1 / px) * (1.0 if won else 0.0) - (1 + fee(px, 1 / px)) for r, px, path, won in rows])
            else:
                kw2 = {k: v for k, v in kw.items() if k != "hold"}
                v = np.array([run(px, path, won, **kw2) for r, px, path, won in rows])
            w, l = v[v > 0], v[v <= 0]
            print(f"   {label:28s} total {v.sum():+8.2f}$  per $1 {v.mean():+.4f}  won {100 * np.mean(v > 0):4.1f}%  "
                  f"avg win {w.mean():+.2f}  avg loss {l.mean():+.2f}")
