"""
"After 2 (or 3) winning trades in a row, be careful with the next one" - does that help the trend rule?

PRE-REGISTERED 2026-11-27, before running.
Rule (local): buy the previous round's winner if it costs 50-85c, sell half at +30%, the rest at +45%, in the
last 60 s sell what is left if under 30c, else hold to the result. $10 a trade.
Data: Polymarket minute prices (5m: ~45 days, 15m: ~90 days; research/pm15m.py cache), entry 30 s into the
round, 1c spread each way, taker fee 0.07*p*(1-p) per share on buys and sells. BTC 1-minute candles (Binance).
Streak = number of the rule's own trades in a row that made money, just before this trade.
Question 1: is the trade after a streak of 2+ (3+) wins worse than the others?
Question 2: "careful" versions, applied ONLY to the trade after a streak of K wins (K = 2 and 3):
  SKIP     do not take it
  HALF     take it with $5
  CONFIRM  take it only if BTC's last full minute (just before the round) moved our way
  STRONG   take it only if BTC moved our way by more than the median move over the previous round
  PRICE60  take it only if it costs at least 60c (the market is more sure)
Passes only if it adds money in BOTH halves of the data AND the trades it removes did worse than a random set
of the same number of trades in at least 95% of 2000 shuffles (one-sided p < 0.05), on both 5m and 15m.
"""
import bisect
import json
import os

import numpy as np

CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "real_data", "pm15m")
STAKE, FEE, SPREAD = 10.0, 0.07, 0.01


def fee(p, n):
    return n * FEE * p * (1 - p)


def price_at(hist, t):
    p = None
    for ts, px in hist:
        if ts > t:
            break
        p = px
    return p


def trade(px, path, won, stake=STAKE):
    """path = [(seconds_left, sell_price)]; local exits."""
    n = stake / px
    cost = stake + fee(px, n)
    left, cash, half = n, 0.0, False
    for rem, sp in path:
        if sp <= 0:
            continue
        if not half and (n * sp - fee(sp, n)) - cost >= 0.30 * stake:
            s = left / 2
            cash += s * sp - fee(sp, s)
            left -= s
            half = True
        elif half and (left * sp - fee(sp, left)) - cost / 2 >= 0.45 * stake / 2:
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
        if not x.get("missing") and len(x.get("up", [])) >= 3:
            rounds[x["start"]] = x
    btc = {t: (o, c) for t, o, c in json.load(open(os.path.join(CACHE, bf)))}
    moves = []
    for s in sorted(rounds):
        a, b = btc.get(s - step), btc.get(s - 60)
        if a and b:
            moves.append(abs(b[1] - a[0]))
    med = float(np.median(moves)) if moves else 0.0
    out = []
    for s in sorted(rounds):
        prev = rounds.get(s - step)
        if not prev:
            continue
        side, x = prev["winner"], rounds[s]
        p = price_at(x["up"], s + 30)
        if p is None:
            continue
        px = (p if side == "Up" else 1 - p) + SPREAD
        if not 0.50 <= px <= 0.85:
            continue
        path = [(s + step - t, (q if side == "Up" else 1 - q) - SPREAD) for t, q in x["up"] if s + 30 < t < s + step]
        sign = 1 if side == "Up" else -1
        last = btc.get(s - 60)
        first = btc.get(s - step)
        confirm = last is not None and sign * (last[1] - last[0]) > 0
        strong = first is not None and last is not None and sign * (last[1] - first[0]) > med
        out.append(dict(s=s, px=px, path=path, won=side == x["winner"], confirm=confirm, strong=strong))
    for t in out:
        t["pnl"] = trade(t["px"], t["path"], t["won"])
    streak = 0
    for t in out:                       # streak of the rule's own winning trades before this one
        t["streak"] = streak
        streak = streak + 1 if t["pnl"] > 0 else 0
    return out


def variant(t, name, k):
    """P&L of trade t under a 'careful' version (only changes trades right after k+ wins)."""
    if t["streak"] < k:
        return t["pnl"]
    if name == "SKIP":
        return 0.0
    if name == "HALF":
        return trade(t["px"], t["path"], t["won"], STAKE / 2)
    if name == "CONFIRM":
        return t["pnl"] if t["confirm"] else 0.0
    if name == "STRONG":
        return t["pnl"] if t["strong"] else 0.0
    if name == "PRICE60":
        return t["pnl"] if t["px"] >= 0.60 else 0.0
    raise ValueError(name)


def shuffle_p(all_pnl, removed):
    """One-sided: how often a random set of the same size did as badly as the removed trades."""
    if len(removed) == 0:
        return 1.0
    rng = np.random.default_rng(7)
    m = np.mean(removed)
    sims = np.array([rng.choice(all_pnl, len(removed), replace=False).mean() for _ in range(2000)])
    return float(np.mean(sims <= m))


def main():
    for tf in ("5m", "15m"):
        rows = load(tf)
        pnl = np.array([t["pnl"] for t in rows])
        days = (rows[-1]["s"] - rows[0]["s"]) / 86400
        print(f"\n=== {tf}: {len(rows)} trades over {days:.0f} days; total {pnl.sum():+.0f}$  "
              f"per trade {pnl.mean():+.2f}$  ({pnl.sum() / days:+.1f}$/day) ===")
        print("  next trade after a streak of N wins:")
        for lo, hi, lab in ((0, 0, "0 (after a loss)"), (1, 1, "1"), (2, 2, "2"), (3, 99, "3+")):
            v = np.array([t["pnl"] for t in rows if lo <= t["streak"] <= hi])
            print(f"    {lab:17s} {len(v):5d} trades  money-making {100 * np.mean(v > 0):4.1f}%  per trade {v.mean():+.2f}$")
        h = len(rows) // 2
        for k in (2, 3):
            for name in ("SKIP", "HALF", "CONFIRM", "STRONG", "PRICE60"):
                v = np.array([variant(t, name, k) for t in rows])
                gain = v - pnl
                removed = [t["pnl"] for t in rows if t["streak"] >= k and variant(t, name, k) == 0.0 and name != "HALF"]
                p = shuffle_p(pnl, removed) if name != "HALF" else float("nan")
                ok = gain[:h].sum() > 0 and gain[h:].sum() > 0 and (name == "HALF" or p < 0.05)
                print(f"  after {k}+ wins, {name:8s} change {gain.sum():+8.1f}$ (halves {gain[:h].sum():+7.1f} / "
                      f"{gain[h:].sum():+7.1f})  skipped {len(removed):4d}  p={p:.2f}  {'PASS' if ok else 'no'}")


if __name__ == "__main__":
    main()
