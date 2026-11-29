"""
Top up the cached Polymarket BTC rounds (5m and 15m) and BTC 1-minute candles to the latest finished round.

Safe version of research/pm15m.py --download: it only appends rounds not cached yet, and MERGES new Binance
spot candles into the existing candle file (it never rewrites the file with fewer candles if Binance fails).
Usage: python3 research/pm_models_topup.py
"""
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from research import pm15m  # noqa: E402

CACHE = pm15m.CACHE


def candles(start_ts, end_ts):
    rows, t0 = [], start_ts * 1000
    while t0 < end_ts * 1000:
        url = f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m&startTime={t0}&limit=1000"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "research-lab"})
            with urllib.request.urlopen(req, timeout=20) as r:
                page = json.loads(r.read())
        except Exception as e:
            print("candles stopped:", e)
            break
        if not page:
            break
        rows += [[int(k[0]) // 1000, float(k[1]), float(k[4])] for k in page]
        t0 = int(page[-1][0]) + 60000
        time.sleep(0.15)
    return rows


def topup(tf):
    pm15m.TF = tf
    pm15m.STEP = 300 if tf == "5m" else 900
    rounds_f = os.path.join(CACHE, "rounds_5m.jsonl" if tf == "5m" else "rounds.jsonl")
    btc_f = os.path.join(CACHE, "btc_1m_5m.json" if tf == "5m" else "btc_1m.json")
    have = {json.loads(ln)["start"] for ln in open(rounds_f) if ln.strip()}
    now = int(time.time())
    last = now - now % pm15m.STEP - pm15m.STEP
    todo = [t for t in range(last, max(have) - 1, -pm15m.STEP) if t not in have]
    print(f"{tf}: {len(have)} cached, {len(todo)} new rounds to fetch", flush=True)
    n = 0
    with ThreadPoolExecutor(12) as ex, open(rounds_f, "a") as f:
        for r in ex.map(pm15m.fetch_round, todo):
            if r.get("unresolved"):
                continue
            f.write(json.dumps(r) + "\n")
            n += 1
    print(f"{tf}: added {n} rounds", flush=True)
    old = json.load(open(btc_f))
    have_c = {r[0] for r in old}
    new = [r for r in candles(old[-1][0] + 60, now) if r[0] not in have_c]
    if new:
        json.dump(sorted(old + new), open(btc_f, "w"))
    print(f"{tf}: candles {len(old)} -> {len(old) + len(new)}", flush=True)


if __name__ == "__main__":
    for tf in ("5m", "15m"):
        topup(tf)
