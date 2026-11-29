"""
Replay the local 5-minute trend rule on the live recorder's tick data and test resting LIMIT sell orders.

PRE-REGISTERED 2026-11-27, before running. Data: real_data/pm_ws/ws_ticks.db (every best bid/ask change and
every trade, ~0.1 s latency). Winners from polymarket_sentinel/round_recorder.db (outcome_official) or
Polymarket's API. $10 per trade.
Entry (local rule): 10 s into the round, the previous round's winner, bought at its best ask if 50-85c.
Exits compared on the same entries:
  NOW (taker)   sell half when the position (at the bid, after the sell fee) is +30%, the rest at +45%;
                last 60 s sell what is left if the bid is under 30c; else hold. Sells pay the taker fee.
  LIMIT strict  right after buying, rest a sell order for half at the price that makes +30% and for the rest at
                +45% (maker: no fee). A resting sell at price T fills only when the best BID reaches T
                (a buyer is willing to pay T). Same last-60 s rule.
  LIMIT trades  same, but it also fills when a trade prints at T or higher.
  HOLD          no exits at all (reference).
Also: how many losing trades were up +30% (or +15%) at some point before losing.
"""
import bisect
import json
import sqlite3
import urllib.request

import numpy as np

WS = "file:real_data/pm_ws/ws_ticks.db?mode=ro"
REC = "file:polymarket_sentinel/round_recorder.db?mode=ro"
STAKE = 10.0


def fee(p, n):
    return n * 0.07 * p * (1 - p)


def winners(rounds):
    out = {}
    try:
        db = sqlite3.connect(REC, uri=True)
        for r, s in db.execute("select round_ts, summary_json from rounds"):
            o = (json.loads(s) or {}).get("outcome_official")
            if o in ("UP", "DOWN"):
                out[int(r)] = o
    except Exception as e:
        print("recorder db:", e)
    missing = [r for r in rounds if r not in out]
    for r in missing:
        try:
            url = f"https://gamma-api.polymarket.com/events?slug=btc-updown-5m-{r}"
            req = urllib.request.Request(url, headers={"User-Agent": "research-lab"})
            with urllib.request.urlopen(req, timeout=15) as f:
                m = json.loads(f.read())[0]["markets"][0]
            o, p = json.loads(m["outcomes"]), [float(x) for x in json.loads(m["outcomePrices"])]
            if max(p) >= 0.99:
                out[r] = "UP" if p[o.index("Up")] > 0.5 else "DOWN"
        except Exception:
            pass
    return out


def simulate(px, bk, trades, won, end, mode):
    n = STAKE / px
    cost = STAKE + fee(px, n)
    left, cash, half = n, 0.0, False
    t1 = (cost + 0.30 * STAKE) / n        # maker sell price that makes the position +30% (no exit fee)
    t2 = (cost + 0.45 * STAKE) / n
    tts = [x[0] for x in trades]
    for t, b, a in bk:
        if b is None or mode == "HOLD":
            continue
        if mode in ("STRICT", "TRADES"):
            def hit(T, t=t, b=b):
                if b >= T:
                    return True
                if mode == "TRADES":
                    j = bisect.bisect_right(tts, t)
                    k = bisect.bisect_right(tts, t - 2)
                    return any(p >= T for _, p in trades[k:j])
                return False
            if not half and t1 < 1 and hit(t1):
                s = left / 2
                cash += s * t1
                left -= s
                half = True
            if half and left > 0 and t2 < 1 and hit(t2):
                cash += left * t2
                left = 0
                break
        else:
            g = (n * b - fee(b, n)) - cost
            if not half and g >= 0.30 * STAKE:
                s = left / 2
                cash += s * b - fee(b, s)
                left -= s
                half = True
            elif half and (left * b - fee(b, left)) - cost / 2 >= 0.45 * STAKE / 2:
                cash += left * b - fee(b, left)
                left = 0
                break
        if end - t <= 60 and 0 < b < 0.30 and left > 0:
            cash += left * b - fee(b, left)
            left = 0
            break
    cash += left * (1.0 if won else 0.0)
    return cash - cost


def main():
    db = sqlite3.connect(WS, uri=True)
    rounds = [r for (r,) in db.execute("select distinct round_ts from book order by round_ts")]
    win = winners(sorted(set(rounds + [r - 300 for r in rounds])))
    rows, skipped_price = [], 0
    for r in rounds:
        side = win.get(r - 300)
        if side is None or r not in win:
            continue
        bk = db.execute("select ts_recv, best_bid, best_ask from book where round_ts=? and label=? order by ts_recv",
                        (r, side)).fetchall()
        tr = db.execute("select ts_recv, price from trades where round_ts=? and label=? order by ts_recv",
                        (r, side)).fetchall()
        if not bk:
            continue
        ts = [x[0] for x in bk]
        i = bisect.bisect_right(ts, r + 10) - 1
        if i < 0 or bk[i][2] is None or r + 10 - ts[i] > 30:
            continue
        px = bk[i][2]
        if not 0.50 <= px <= 0.85:
            skipped_price += 1
            continue
        rows.append(dict(r=r, side=side, px=px, bk=[x for x in bk[i + 1:] if x[0] < r + 300], tr=tr,
                         won=win[r] == side))
    hours = len(rounds) * 300 / 3600          # recorded time only (the Mac was off for a while)
    print(f"recorded {len(rounds)} rounds over {hours:.1f} h; rule took {len(rows)} trades "
          f"(skipped {skipped_price} for price outside 50-85c)")
    print(f"previous-winner side actually won: {sum(x['won'] for x in rows)}/{len(rows)} "
          f"= {100 * np.mean([x['won'] for x in rows]):.1f}%;  average entry price {np.mean([x['px'] for x in rows]) * 100:.1f}c "
          f"(the price says it should win about that often)")
    labels = {"NOW": "NOW: sell at market (taker)", "STRICT": "LIMIT sells, strict fill",
              "TRADES": "LIMIT sells, fill on trades", "HOLD": "HOLD to result (reference)"}
    for mode in ("NOW", "STRICT", "TRADES", "HOLD"):
        v = np.array([simulate(x["px"], x["bk"], x["tr"], x["won"], x["r"] + 300, mode) for x in rows])
        w, l = v[v > 0], v[v <= 0]
        print(f"  {labels[mode]:30s} total {v.sum():+8.2f}$  per trade {v.mean():+.2f}$  "
              f"positive {100 * np.mean(v > 0):4.1f}%  avg win {w.mean():+.2f}  avg loss {l.mean():+.2f}  "
              f"=> {v.sum() / hours * 24:+.1f}$/day")
    los = [x for x in rows if not x["won"]]
    def peak(x):
        return max((b for _, b, _ in x["bk"] if b is not None), default=0)
    up30 = sum(1 for x in los if peak(x) >= x["px"] * 1.33)
    up15 = sum(1 for x in los if peak(x) >= x["px"] * 1.15)
    print(f"losing trades: {len(los)}; were up +15% at some point: {up15}; up ~+30% (enough to sell half): {up30}")
    wins = [x for x in rows if x["won"]]
    dip = sum(1 for x in wins if min((b for _, b, _ in x["bk"] if b), default=1) <= x["px"] * 0.5)
    print(f"winning trades: {len(wins)}; dropped to half price at some point before winning: {dip}")
    hrs = {}
    for x in rows:
        h = (x["r"] % 86400) // 3600
        hrs.setdefault(h, []).append(simulate(x["px"], x["bk"], x["tr"], x["won"], x["r"] + 300, "NOW"))
    print("by UTC hour (NOW):", " ".join(f"{h:02d}:{sum(v):+.0f}({len(v)})" for h, v in sorted(hrs.items())))


if __name__ == "__main__":
    main()
