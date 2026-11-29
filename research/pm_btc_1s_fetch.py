"""
BTCUSDT 1-second candles for the first 60 s of every 5-minute round (15-minute rounds start on the same
boundaries), from Binance's public daily files (data.binance.vision), else the klines API.
Output: real_data/pm15m/btc_1s_starts.json = {round_start: [[second, open, close], ...]}.
Downloaded zips are kept as data in real_data/pm15m/btc_1s_zips/ (parsed as CSV, never executed).
Usage: python3 research/pm_btc_1s_fetch.py [first_day YYYY-MM-DD]
"""
import csv
import io
import json
import os
import sys
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "real_data", "pm15m", "btc_1s_starts.json")
ZIPS = os.path.join(ROOT, "real_data", "pm15m", "btc_1s_zips")
URL = "https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1s/BTCUSDT-1s-{d}.zip"
KEEP = 60


def _get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "research-lab"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def day_rows(d: date):
    path = os.path.join(ZIPS, f"BTCUSDT-1s-{d}.zip")
    if not os.path.exists(path):
        try:
            data = _get(URL.format(d=d))
        except Exception:
            return d, None
        with open(path, "wb") as f:
            f.write(data)
    out = {}
    with zipfile.ZipFile(path) as z:
        name = z.namelist()[0]
        for row in csv.reader(io.TextIOWrapper(z.open(name))):
            try:
                t = int(row[0])
            except ValueError:
                continue
            t = t // 1_000_000 if t > 10**14 else t // 1000          # files may use micro- or milliseconds
            off = t % 300
            if off < KEEP:
                out.setdefault(t - off, []).append([off, float(row[1]), float(row[4])])
    return d, out


def api_rows(start):
    try:
        rows = json.loads(_get(f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1s"
                               f"&startTime={start * 1000}&limit={KEEP}", timeout=20))
    except Exception:
        return start, None
    return start, [[int(k[0]) // 1000 - start, float(k[1]), float(k[4])] for k in rows if int(k[0]) // 1000 - start < KEEP]


def main():
    os.makedirs(ZIPS, exist_ok=True)
    first = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date(2026, 8, 26)
    today = datetime.now(timezone.utc).date()
    data = json.load(open(OUT)) if os.path.exists(OUT) else {}
    days = [first + timedelta(i) for i in range((today - first).days + 1)]
    missing_days = []
    with ThreadPoolExecutor(6) as ex:
        for d, rows in ex.map(day_rows, days):
            if rows is None:
                missing_days.append(d)
                continue
            for k, v in rows.items():
                data[str(k)] = sorted(v)
    print(f"daily files: {len(days) - len(missing_days)} days; no file yet for {[str(d) for d in missing_days]}", flush=True)
    now = int(time.time())
    starts = []
    for d in missing_days:
        s0 = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
        starts += [s for s in range(s0, s0 + 86400, 300) if s + KEEP < now and str(s) not in data]
    with ThreadPoolExecutor(4) as ex:
        for s, rows in ex.map(api_rows, starts):
            if rows:
                data[str(s)] = rows
            time.sleep(0.05)
    json.dump(data, open(OUT, "w"))
    print(f"round starts with 1 s candles: {len(data)}", flush=True)


if __name__ == "__main__":
    main()
