"""Test (user's idea 2026-11-29): after a loss, cool down before trading again.

Entry as the bots: previous round's winner at 50-85c, ~10 s in (A) / 30 s in (B), $10, held to the result,
taker fee 0.07*p*(1-p) per share. Compared on the same rounds:
  none          trade every eligible round
  skip K        after a loss, sit out the next K rounds
  wait-for-win  after a loss, keep "paper-watching": trade again only after a watched round would have won
  3-in-a-row    today's day plan: after 3 losses in a row, watch 3 rounds
Data A: recorder bid/ask since 2026-11-23. Data B: minute prices, ~41 days.
"""
import collections
import datetime as dt

from research.pm_min50_test import data_a, data_b, fee


def pnl(px, won):
    n = 10 / px
    return (n if won else 0.0) - 10 - fee(px, n)


def sim(rows, mode, k=0):
    out, block_until, waiting, streak = [], 0, False, 0
    for r, px, won in rows:
        p = pnl(px, won)
        if mode == "wait":
            if waiting:
                if won:
                    waiting = False                 # the watched round would have won: trade again next round
                continue
            out.append((r, p))
            if not won:
                waiting = True
            continue
        if r < block_until:
            continue
        out.append((r, p))
        if mode == "skip" and not won:
            block_until = r + 300 * (k + 1)
        if mode == "streak":
            streak = streak + 1 if not won else 0
            if streak >= 3:
                block_until, streak = r + 300 * 4, 0
    return out


for name, src in (("A) real bid/ask, ~6 days", data_a), ("B) minute prices, ~41 days", data_b)):
    rows = sorted((r, px, won) for r, px, _, won in src() if 0.50 <= px <= 0.85)
    print(f"\n{name}: {len(rows)} eligible rounds")
    for label, mode, k in (("no cool-down", "none", 0), ("3 losses in a row -> watch 3 (now)", "streak", 0),
                           ("after a loss skip 1 round", "skip", 1), ("after a loss skip 2 rounds", "skip", 2),
                           ("after a loss skip 3 rounds", "skip", 3), ("after a loss wait for a win", "wait", 0)):
        t = sim(rows, mode, k)
        days = collections.defaultdict(float)
        for r, p in t:
            days[dt.datetime.utcfromtimestamp(r).date()] += p
        tot = sum(p for _, p in t)
        won = sum(p > 0 for _, p in t)
        print(f"  {label:36s} {len(t):5d} trades  won {won / len(t):4.0%}  total {tot:+9.2f}  per trade {tot / len(t):+.2f}"
              f"  green days {sum(v > 0 for v in days.values())}/{len(days)}")
    # do losses cluster? win rate right after a loss vs right after a win (consecutive eligible rounds)
    after = {True: [0, 0], False: [0, 0]}
    for (r0, _, w0), (r1, _, w1) in zip(rows, rows[1:]):
        if r1 - r0 == 300:
            after[w0][0] += w1
            after[w0][1] += 1
    print(f"  next round won: after a win {after[True][0] / after[True][1]:.0%} ({after[True][1]}), "
          f"after a loss {after[False][0] / after[False][1]:.0%} ({after[False][1]})")
