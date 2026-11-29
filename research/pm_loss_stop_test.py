"""
Daily LOSS stop on top of the user's day plan (stop at +$20, 3-in-a-row cool-downs): does it help?

PRE-REGISTERED 2026-11-28, before running. Same data and day plan as research/pm_day_guard_test.py (days run
00:00-24:00 UTC). Variant: also stop for the day once the day's P&L is at or below -L dollars,
L in {10, 20, 30, 40, 60} (5M trades are $10, 15M trades $20).
Two questions:
  1. Does it lose less per day? Passes if the average per day improves vs no loss stop in BOTH halves of the
     days, on both 5m and 15m.
  2. Does it pick better trades? Only if the money per trade also improves; otherwise it just trades less.
"""
import numpy as np

from pm_day_guard_test import TARGET, day_plan, load

STOPS = (None, -10.0, -20.0, -30.0, -40.0, -60.0)


def main():
    for tf in ("5m", "15m"):
        rows, step = load(tf)
        base_taken, base_days = day_plan(rows, step, lambda t: True)
        keys = sorted(base_days)
        h = len(keys) // 2
        bd = np.array([base_days[k] for k in keys])
        print(f"\n=== {tf}: {len(keys)} days ===")
        for L in STOPS:
            taken, days = day_plan(rows, step, lambda t: True, loss_stop=L)
            dv = np.array([days[k] for k in keys])
            g1, g2 = (dv[:h] - bd[:h]).mean(), (dv[h:] - bd[h:]).mean()
            ok = L is not None and g1 > 0 and g2 > 0
            print(f"  stop {('none' if L is None else f'{L:+.0f}$'):>6s}: {len(taken):5d} trades  per trade {taken.mean():+.2f}$  "
                  f"per day {dv.mean():+6.1f}$  (halves vs none {g1:+5.1f} / {g2:+5.1f})  days at +$20 {np.mean(dv >= TARGET) * 100:3.0f}%  "
                  f"losing days {np.mean(dv < 0) * 100:3.0f}%  worst {dv.min():+5.0f}$  {'loses less' if ok else ''}")


if __name__ == "__main__":
    main()


def control(L=-30.0, shifts=(0, 3 * 3600)):
    """Check: are the trades the loss stop skips worse than random trades (2000 shuffles), and does the result
    survive moving the day boundary by 3 hours?"""
    import pm_day_guard_test as g
    rng = np.random.default_rng(7)
    for tf in ("5m", "15m"):
        rows, step = load(tf)
        for sh in shifts:
            g.TZ_OFF = sh
            base, bdays = day_plan(rows, step, lambda t: True)
            stop, sdays = day_plan(rows, step, lambda t: True, loss_stop=L)
            # trades the stop skipped = taken without the stop but not with it
            ids_b = set(_taken_ids(rows, step, None))
            ids_s = set(_taken_ids(rows, step, L))
            skipped = np.array([rows[i]["pnl"] for i in sorted(ids_b - ids_s)])
            pool = np.array([rows[i]["pnl"] for i in sorted(ids_b)])
            sims = np.array([rng.choice(pool, len(skipped), replace=False).mean() for _ in range(2000)])
            p = float(np.mean(sims <= skipped.mean()))
            print(f"  {tf} day starts {sh // 3600:+d} h: stop {L:+.0f}$ per trade {stop.mean():+.2f}$ vs none {base.mean():+.2f}$; "
                  f"skipped {len(skipped)} trades averaged {skipped.mean():+.2f}$ (random sets: {sims.mean():+.2f}$, p={p:.2f})")
    g.TZ_OFF = 0


def _taken_ids(rows, step, L):
    """Indexes of the trades the day plan takes (same logic as pm_day_guard_test.day_plan, keeping identities)."""
    import pm_day_guard_test as g
    for i, t in enumerate(rows):
        t["_i"] = i
    out = []
    days, day, stopped = {}, None, False
    sw = sl = 0
    watch, need = 0, False
    for t in rows:
        d = (t["s"] + g.TZ_OFF) // 86400
        if d != day:
            day, stopped, sw, sl, watch, need = d, False, 0, 0, 0, False
            days[d] = 0.0
        if stopped or t["s"] < watch or (need and not t["agree"]):
            continue
        need = False
        days[d] += t["pnl"]
        out.append(t["_i"])
        sw, sl = (sw + 1, 0) if t["pnl"] > 0 else (0, sl + 1)
        if sw >= g.STREAK or sl >= g.STREAK:
            watch, need, sw, sl = t["s"] + step * (g.WATCH + 1), True, 0, 0
        if days[d] >= g.TARGET or (L is not None and days[d] <= L):
            stopped = True
    return out


if __name__ == "__main__":
    print("\ncontrols:")
    control()
