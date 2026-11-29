"""
Real-time recorder for Polymarket BTC 5-minute rounds (research only; places no orders).

Why: the market-making test (research/pm5m_maker_hedge.py) needs to know whether reacting within a
fraction of a second (cancelling quotes when BTC moves) avoids getting filled on the losing side. The
existing round recorder polls every ~2 s; this one listens to live streams and saves every update.

Streams (all public, no keys):
  Polymarket order book   wss://ws-subscriptions-clob.polymarket.com/ws/market   best bid/ask on every
                          change, every trade, for the Up and Down tokens of the current and next round
  Polymarket crypto price wss://ws-live-data.polymarket.com (legacy RTDS)        Chainlink BTC/USD (the
                          resolution source). It answers a subscription with the last ~60 one-second
                          points and then stays quiet, so the recorder re-subscribes every 30 s.
  Binance futures         wss://fstream.binance.com/ws/btcusdt@bookTicker         BTC best bid/ask
Saved to real_data/pm_ws/ws_ticks.db (own file; nothing else is touched):
  book(ts_recv, ts_ex, round_ts, label, best_bid, best_ask)        label = UP / DOWN
  trades(ts_recv, ts_ex, round_ts, label, price, size, side)
  btc(ts_recv, ts_ex, source, price)                               source = binance_ws / rtds_binance / rtds_chainlink
  rounds(round_ts, up_token, down_token)

Usage:
  python3 -m research.pm_ws_recorder              # run until stopped (Ctrl-C)
  python3 -m research.pm_ws_recorder --seconds 60 # short test run
"""

import argparse
import asyncio
import json
import os
import sqlite3
import time
import urllib.request

import websockets

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "real_data", "pm_ws", "ws_ticks.db")
CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
RTDS_WS = "wss://ws-live-data.polymarket.com"
BINANCE_WS = "wss://fstream.binance.com/ws/btcusdt@bookTicker"
ROUND = 300


def now():
    return time.time()


class Store:
    def __init__(self, path=DB_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS book (ts_recv REAL, ts_ex REAL, round_ts INTEGER, label TEXT, best_bid REAL, best_ask REAL);
            CREATE TABLE IF NOT EXISTS trades (ts_recv REAL, ts_ex REAL, round_ts INTEGER, label TEXT, price REAL, size REAL, side TEXT);
            CREATE TABLE IF NOT EXISTS btc (ts_recv REAL, ts_ex REAL, source TEXT, price REAL);
            CREATE TABLE IF NOT EXISTS rounds (round_ts INTEGER PRIMARY KEY, up_token TEXT, down_token TEXT);
            CREATE INDEX IF NOT EXISTS book_ts ON book(round_ts, ts_recv);
            CREATE INDEX IF NOT EXISTS btc_ts ON btc(source, ts_recv);
        """)
        self.buf = {"book": [], "trades": [], "btc": []}
        self.counts = {"book": 0, "trades": 0, "btc": 0}

    def add(self, table, row):
        self.buf[table].append(row)

    def flush(self):
        for table, rows in self.buf.items():
            if rows:
                ph = ",".join("?" * len(rows[0]))
                self.db.executemany(f"INSERT INTO {table} VALUES ({ph})", rows)
                self.counts[table] += len(rows)
                self.buf[table] = []
        self.db.commit()


def round_tokens(round_ts):
    """(up_token, down_token) for the BTC 5-minute round starting at round_ts, or None."""
    url = f"https://gamma-api.polymarket.com/events?slug=btc-updown-5m-{round_ts}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-lab"}), timeout=15) as r:
            ev = json.loads(r.read())
        m = ev[0]["markets"][0]
        outcomes, tokens = json.loads(m["outcomes"]), json.loads(m["clobTokenIds"])
        return tokens[outcomes.index("Up")], tokens[outcomes.index("Down")]
    except Exception:
        return None


class Recorder:
    def __init__(self, store):
        self.store = store
        self.assets = {}                       # token -> (round_ts, label)
        self.ws = None
        self.stop_at = None
        self.last_top = {}                     # (round_ts, label) -> (bid, ask): store changes only
        self.last_chainlink_ts = 0.0

    def wanted_rounds(self):
        cur = int(now()) // ROUND * ROUND
        return [cur, cur + ROUND]

    async def refresh_assets(self):
        """Subscribe the current and next round's tokens; drop rounds that ended over a minute ago."""
        loop = asyncio.get_running_loop()
        for r in self.wanted_rounds():
            if any(v[0] == r for v in self.assets.values()):
                continue
            toks = await loop.run_in_executor(None, round_tokens, r)
            if not toks:
                continue
            up, down = toks
            self.assets[up], self.assets[down] = (r, "UP"), (r, "DOWN")
            self.store.db.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?)", (r, up, down))
            if self.ws is not None:
                await self.ws.send(json.dumps({"assets_ids": [up, down], "operation": "subscribe"}))
        old = [t for t, (r, _) in self.assets.items() if r + ROUND + 60 < now()]
        if old and self.ws is not None:
            await self.ws.send(json.dumps({"assets_ids": old, "operation": "unsubscribe"}))
        for t in old:
            self.assets.pop(t, None)

    def add_top(self, t_recv, ts_ex, a, bid, ask):
        key = (a[0], a[1])
        if self.last_top.get(key) != (bid, ask):
            self.last_top[key] = (bid, ask)
            self.store.add("book", (t_recv, ts_ex, a[0], a[1], bid, ask))

    def on_clob(self, msg):
        t_recv = now()
        items = msg if isinstance(msg, list) else [msg]
        for m in items:
            et = m.get("event_type")
            ts_ex = float(m.get("timestamp", 0)) / 1000.0 if m.get("timestamp") else None
            if et == "best_bid_ask":
                a = self.assets.get(m.get("asset_id"))
                if a:
                    self.add_top(t_recv, ts_ex, a, float(m["best_bid"]), float(m["best_ask"]))
            elif et == "book":
                a = self.assets.get(m.get("asset_id"))
                if a:
                    bids = [float(x["price"]) for x in m.get("bids", [])]
                    asks = [float(x["price"]) for x in m.get("asks", [])]
                    self.add_top(t_recv, ts_ex, a, max(bids) if bids else None, min(asks) if asks else None)
            elif et == "price_change":
                for ch in m.get("price_changes", []):
                    a = self.assets.get(ch.get("asset_id"))
                    if a and ch.get("best_bid") is not None and ch.get("best_ask") is not None:
                        self.add_top(t_recv, ts_ex, a, float(ch["best_bid"]), float(ch["best_ask"]))
            elif et == "last_trade_price":
                a = self.assets.get(m.get("asset_id"))
                if a:
                    self.store.add("trades", (t_recv, ts_ex, a[0], a[1], float(m["price"]), float(m.get("size", 0)), m.get("side")))

    async def clob_loop(self):
        backoff = 1
        while not self.done():
            try:
                async with websockets.connect(CLOB_WS, ping_interval=None, max_size=2 ** 22) as ws:
                    self.ws = ws
                    self.assets = {}
                    await self.refresh_assets()
                    toks = list(self.assets)
                    await ws.send(json.dumps({"assets_ids": toks, "type": "market", "custom_feature_enabled": True}))
                    backoff = 1
                    last_ping = last_refresh = now()
                    while not self.done():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            if raw and raw not in ("PONG", "pong"):
                                try:
                                    msg = json.loads(raw)
                                except ValueError:
                                    msg = None                       # non-JSON notice: ignore
                                if msg is not None:
                                    self.on_clob(msg)
                        except asyncio.TimeoutError:
                            pass
                        if now() - last_ping >= 10:
                            await ws.send("PING")
                            last_ping = now()
                        if now() - last_refresh >= 5:
                            await self.refresh_assets()
                            last_refresh = now()
            except Exception as e:
                print(f"[clob] reconnecting after {type(e).__name__}: {e}", flush=True)
                self.ws = None
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def binance_loop(self):
        backoff = 1
        while not self.done():
            try:
                async with websockets.connect(BINANCE_WS, max_size=2 ** 20) as ws:
                    backoff = 1
                    last = 0.0
                    while not self.done():
                        try:
                            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                        except asyncio.TimeoutError:
                            continue
                        t = now()
                        if t - last >= 0.1:                  # keep at most 10 BTC quotes a second
                            mid = (float(m["b"]) + float(m["a"])) / 2
                            self.store.add("btc", (t, float(m.get("E", 0)) / 1000.0, "binance_ws", mid))
                            last = t
            except Exception as e:
                print(f"[binance] reconnecting after {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def rtds_loop(self):
        """Chainlink BTC/USD via Polymarket's legacy RTDS. Each subscription returns the last ~60 one-second
        points, so re-subscribe every 30 s and keep the new ones. Optional: stops quietly if retired."""
        failures = 0
        while not self.done() and failures < 5:
            try:
                async with websockets.connect(RTDS_WS, ping_interval=None, max_size=2 ** 20) as ws:
                    await ws.send(json.dumps({"action": "subscribe", "subscriptions": [
                        {"topic": "crypto_prices_chainlink", "type": "*", "filters": json.dumps({"symbol": "btc/usd"})}]}))
                    got = False
                    t0 = now()
                    while not self.done() and now() - t0 < 10:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        try:
                            m = json.loads(raw) if raw else None
                        except ValueError:
                            m = None
                        p = (m or {}).get("payload") or {}
                        points = p.get("data") if isinstance(p, dict) and isinstance(p.get("data"), list) else \
                            ([p] if isinstance(p, dict) and p.get("value") is not None else [])
                        for pt in points:
                            ts = float(pt.get("timestamp", 0)) / 1000.0
                            if ts > self.last_chainlink_ts and pt.get("value") is not None:
                                self.store.add("btc", (now(), ts, "rtds_chainlink", float(pt["value"])))
                                self.last_chainlink_ts = ts
                                got = True
                        if got:
                            break
                failures = 0 if got else failures + 1
            except Exception as e:
                failures += 1
                print(f"[rtds] {type(e).__name__}: {e} (attempt {failures}/5)", flush=True)
            await asyncio.sleep(30)
        if failures >= 5:
            print("[rtds] Chainlink feed unavailable; Binance stream still records BTC", flush=True)

    async def flush_loop(self):
        last_report = now()
        while not self.done():
            await asyncio.sleep(1.0)
            self.store.flush()
            if now() - last_report >= 60:
                c = self.store.counts
                print(f"[{time.strftime('%H:%M:%S', time.gmtime())} UTC] saved book {c['book']} | trades {c['trades']} | "
                      f"btc {c['btc']} | rounds tracked {sorted({r for r, _ in self.assets.values()})}", flush=True)
                last_report = now()
        self.store.flush()

    def done(self):
        return self.stop_at is not None and now() >= self.stop_at

    async def run(self, seconds=None):
        self.stop_at = now() + seconds if seconds else None
        await asyncio.gather(self.clob_loop(), self.binance_loop(), self.rtds_loop(), self.flush_loop())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--db", default=DB_PATH)
    a = ap.parse_args(argv)
    store = Store(a.db)
    print(f"recording to {a.db}", flush=True)
    try:
        asyncio.run(Recorder(store).run(a.seconds))
    except KeyboardInterrupt:
        store.flush()
    c = store.counts
    print(f"done: book {c['book']} | trades {c['trades']} | btc {c['btc']}", flush=True)


if __name__ == "__main__":
    main()
