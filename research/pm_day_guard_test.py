"""
The user's day plan for the local trend bots (2026-11-28): does it help?

PRE-REGISTERED 2026-11-28, before running.
Rule (local): buy the previous round's winner at 50-85c, half at +30%, rest at +45%, last 60 s under 30c sells,
else hold. 5M $10, 15M $20. Same minute data, spread and fees as research/pm_streak_test.py.
Market check: BTC's move over the hour before the round (15 one-minute candles for 5M, 60 for 15M), from the
open of the first candle to the close of the last one before the round starts.
  Bullish if the move is above +T, Bearish if below -T, else Sideways; T = half the median absolute move.
Variants:
  BASE      every trade
  NOTAGAINST skip trades where the check points the other way (Bullish for a DOWN buy, Bearish for UP)
  AGREE     trade only when the check points our way
  DAY       the user's day plan on top of BASE: a day starts at 00:00 UTC; stop for the day once the
            day's profit reaches $20; after 3 wins in a row or 3 losses in a row, watch 3 rounds, then trade
            again only when the market check agrees with the side (the streak then starts again from 0)
  DAY+NA    DAY on top of NOTAGAINST
A filter passes only if it adds money in both halves of the data on both 5m and 15m.
"""
import json
import os
import time
from collections import defaultdict

import numpy as np

from pm_streak_test import CACHE, SPREAD, price_at, trade

TARGET, STREAK, WATCH = 20.0, 3, 3
TZ_OFF = 0                    # the day runs 00:00-24:00 UTC (03:00 on the user's computer)


def load(tf):
    step, n = (300, 15) if tf == "5m" else (900, 60)
    stake = 10.0 if tf == "5m" else 20.0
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
    moves = {}
    for s in rounds:
        a, b = btc.get(s - 60 * n), btc.get(s - 60)
        if a and b:
            moves[s] = b[1] - a[0]
    thr = 0.5 * float(np.median([abs(v) for v in moves.values()]))
    out = []
    for s in sorted(rounds):
        prev = rounds.get(s - step)
        if not prev or s not in moves:
            continue
        side, x = prev["winner"], rounds[s]
        p = price_at(x["up"], s + 30)
        if p is None:
            continue
        px = (p if side == "Up" else 1 - p) + SPREAD
        if not 0.50 <= px <= 0.85:
            continue
        path = [(s + step - t, (q if side == "Up" else 1 - q) - SPREAD) for t, q in x["up"] if s + 30 < t < s + step]
        mv = moves[s]
        trend = "Bullish" if mv > thr else "Bearish" if mv < -thr else "Sideways"
        ours = "Bullish" if side == "Up" else "Bearish"
        theirs = "Bearish" if side == "Up" else "Bullish"
        out.append(dict(s=s, pnl=trade(px, path, side == x["winner"], stake), agree=trend == ours,
                        against=trend == theirs))
    return out, step


def day_plan(rows, step, keep, loss_stop=None):
    """loss_stop: stop for the day once the day's P&L is at or below this (e.g. -30.0); None = no loss stop."""
    days = defaultdict(float)
    streak_w = streak_l = 0
    watch_until, need_agree = 0, False
    day, stopped = None, False
    taken = []
    for t in rows:
        d = (t["s"] + TZ_OFF) // 86400
        if d != day:                     # 00:00 UTC: a fresh day (the bot resets streaks and cool-downs too)
            day, stopped = d, False
            streak_w = streak_l = 0
            watch_until, need_agree = 0, False
        days[d] += 0.0
        if stopped or not keep(t) or t["s"] < watch_until:
            continue
        if need_agree and not t["agree"]:
            continue
        need_agree = False
        days[d] += t["pnl"]
        taken.append(t["pnl"])
        if t["pnl"] > 0:
            streak_w, streak_l = streak_w + 1, 0
        else:
            streak_w, streak_l = 0, streak_l + 1
        if streak_w >= STREAK or streak_l >= STREAK:
            watch_until, need_agree = t["s"] + step * (WATCH + 1), True
            streak_w = streak_l = 0
        if days[d] >= TARGET or (loss_stop is not None and days[d] <= loss_stop):
            stopped = True
    return np.array(taken), days


def main():
    print(f"local time offset {TZ_OFF / 3600:+.0f} h")
    for tf in ("5m", "15m"):
        rows, step = load(tf)
        n_days = (rows[-1]["s"] - rows[0]["s"]) / 86400
        h = len(rows) // 2
        print(f"\n=== {tf}: {len(rows)} trades over {n_days:.0f} days ===")
        for name, keep in (("BASE", lambda t: True), ("NOTAGAINST", lambda t: not t["against"]),
                           ("AGREE", lambda t: t["agree"])):
            v = np.array([t["pnl"] if keep(t) else 0.0 for t in rows])
            k = sum(1 for t in rows if keep(t))
            base = np.array([t["pnl"] for t in rows])
            gain = v - base
            print(f"  {name:10s} {k:5d} trades  total {v.sum():+8.0f}$  per trade {v.sum() / max(k, 1):+.2f}$  "
                  f"{v.sum() / n_days:+6.1f}$/day   vs BASE halves {gain[:h].sum():+6.0f} / {gain[h:].sum():+6.0f}")
        for name, keep in (("DAY", lambda t: True), ("DAY+NA", lambda t: not t["against"])):
            taken, days = day_plan(rows, step, keep)
            dv = np.array(list(days.values()))
            print(f"  {name:10s} {len(taken):5d} trades  total {taken.sum():+8.0f}$  per trade {taken.mean():+.2f}$  "
                  f"{dv.mean():+6.1f}$/day   days at +$20: {np.mean(dv >= TARGET) * 100:3.0f}%  "
                  f"losing days: {np.mean(dv < 0) * 100:3.0f}%  worst day {dv.min():+.0f}$  best {dv.max():+.0f}$")


if __name__ == "__main__":
    main()
