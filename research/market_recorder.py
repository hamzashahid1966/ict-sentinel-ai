"""
Multi-market recorder (Market Research Architecture V2, phase 1). Research only: places no orders.

Records every Polymarket crypto Up/Down market the research may need, 24/7:
  coins      BTC, ETH, SOL, XRP
  rounds     5m, 15m, 1h, 4h (4h rounds start at 01, 05, 09, 13, 17, 21 UTC)
  -> 16 live markets at a time (current round + the next one subscribed)

Per round it saves (all timestamps: our receive time, plus the exchange's own time where it sends one):
  quotes   every change of the best bid / best ask of the UP and the DOWN token (Polymarket market WebSocket:
           `best_bid_ask` events and the best prices carried in every `price_change` update; the
           `best_bid_ask` events alone miss about half the changes, so every frame is read)
  trades   every executed trade: price, size, aggressive side
  depth    the top 10 price levels each side, sampled once a second for the current rounds (one batched REST
           call for all tokens), stored only when it changed
  prices   Binance futures best bid/ask mid (<= 10 a second per coin) and Chainlink <coin>/USD (Polymarket's
           settlement source, via its RTDS feed, 1 point a second)
  rounds   slug, condition id, tokens, start / end, tick size, minimum order size, fee type and schedule,
           price to beat (refetched after the close for 5m / 15m, which publish it late), official result
  events   start / stop / reconnects / quiet markets, and a once-a-minute health line, so gaps are visible

Files (real_data/market_rec/, ignored by git):
  rounds.db                one small permanent file: rounds, tokens (token -> small integer id)
  days/YYYY-MM-DD.db       one file per UTC day: quotes, trades, depth, prices, events, health
  days/YYYY-MM-DD.db.gz    finished days are compressed automatically after midnight UTC
Safety: depth sampling stops (logged) if free disk space falls under 10 GB.

Usage:
  python3 -m research.market_recorder                # run until stopped (Ctrl-C)
  python3 -m research.market_recorder --seconds 120  # short test run
"""

import argparse
import asyncio
import gzip
import json
import os
import shutil
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import websockets

from polymarket_sentinel.crypto_5m.chainlink_feed import parse_rtds_frame

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.join(ROOT, "real_data", "market_rec")
CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
RTDS_WS = "wss://ws-live-data.polymarket.com"
BOOKS_URL = "https://clob.polymarket.com/books"
GAMMA = "https://gamma-api.polymarket.com/events?slug={slug}"
COINS = ("btc", "eth", "sol", "xrp")
TIMEFRAMES = {"5m": (300, 0), "15m": (900, 0), "1h": (3600, 0), "4h": (14400, 3600)}   # step, offset (s)
BINANCE_WS = "wss://fstream.binance.com/stream?streams=" + "/".join(f"{c}usdt@bookTicker" for c in COINS)
DEPTH_LEVELS = 10
MIN_FREE_GB = 10.0
UA = {"User-Agent": "research-lab"}


def now() -> float:
    return time.time()


def round_start(tf: str, t: float) -> int:
    step, off = TIMEFRAMES[tf]
    return int((t - off) // step * step + off)


def slug(coin: str, tf: str, start: int) -> str:
    return f"{coin}-updown-{tf}-{start}"


def parse_event(ev: list) -> Optional[Dict]:
    """Gamma event JSON -> round facts (None if missing)."""
    if not ev:
        return None
    e = ev[0]
    m = e["markets"][0]
    try:
        outcomes, tokens = json.loads(m["outcomes"]), json.loads(m["clobTokenIds"])
        prices = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
    except (KeyError, ValueError, TypeError):
        return None
    up_i = outcomes.index("Up")
    result = None
    if m.get("closed") and prices and max(prices) >= 0.99:
        result = "UP" if prices[up_i] > 0.5 else "DOWN"
    ptb = (e.get("eventMetadata") or {}).get("priceToBeat")
    return {"condition_id": m.get("conditionId"), "up_token": tokens[up_i], "down_token": tokens[1 - up_i],
            "tick": float(m.get("orderPriceMinTickSize") or 0.01), "min_size": float(m.get("orderMinSize") or 0),
            "fee_type": m.get("feeType"), "fee_schedule": json.dumps(m.get("feeSchedule")),
            "price_to_beat": float(ptb) if ptb is not None else None, "result": result,
            "closed": bool(m.get("closed"))}


def fetch_event(coin: str, tf: str, start: int) -> Optional[Dict]:
    try:
        req = urllib.request.Request(GAMMA.format(slug=slug(coin, tf, start)), headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            return parse_event(json.loads(r.read()))
    except Exception:
        return None


def fetch_books(tokens: List[str]) -> List[dict]:
    out = []
    for i in range(0, len(tokens), 20):
        body = json.dumps([{"token_id": t} for t in tokens[i:i + 20]]).encode()
        req = urllib.request.Request(BOOKS_URL, data=body, headers={**UA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            out += json.loads(r.read())
    return out


def top_levels(book: dict) -> Tuple[str, str]:
    """Top DEPTH_LEVELS levels as compact 'price:size,...' strings, best first."""
    bids = sorted(((float(x["price"]), float(x["size"])) for x in book.get("bids", [])), reverse=True)[:DEPTH_LEVELS]
    asks = sorted((float(x["price"]), float(x["size"])) for x in book.get("asks", []))[:DEPTH_LEVELS]
    enc = lambda lv: ",".join(f"{p:g}:{s:g}" for p, s in lv)
    return enc(bids), enc(asks)


# ------------------------------------------------------------------ storage
class RoundsDB:
    """Permanent small file: one row per round, one row per token."""

    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS rounds (coin TEXT, tf TEXT, round_ts INTEGER, end_ts INTEGER, slug TEXT,
                condition_id TEXT, up_token TEXT, down_token TEXT, tick REAL, min_size REAL, fee_type TEXT,
                fee_schedule TEXT, price_to_beat REAL, result TEXT, result_ts REAL, first_seen REAL,
                PRIMARY KEY (coin, tf, round_ts));
            CREATE TABLE IF NOT EXISTS tokens (tok INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE,
                coin TEXT, tf TEXT, round_ts INTEGER, side TEXT);
        """)
        self.tok_ids: Dict[str, int] = {t: i for i, t in self.db.execute("select tok, token from tokens")}

    def add_round(self, coin, tf, start, info) -> Tuple[int, int]:
        step, _ = TIMEFRAMES[tf]
        self.db.execute("INSERT OR IGNORE INTO rounds VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (coin, tf, start, start + step, slug(coin, tf, start), info["condition_id"], info["up_token"],
                         info["down_token"], info["tick"], info["min_size"], info["fee_type"], info["fee_schedule"],
                         info["price_to_beat"], info["result"], now() if info["result"] else None, now()))
        ids = []
        for side, tok in (("UP", info["up_token"]), ("DOWN", info["down_token"])):
            if tok not in self.tok_ids:
                cur = self.db.execute("INSERT OR IGNORE INTO tokens (token, coin, tf, round_ts, side) VALUES (?,?,?,?,?)",
                                      (tok, coin, tf, start, side))
                self.tok_ids[tok] = cur.lastrowid or self.db.execute(
                    "select tok from tokens where token=?", (tok,)).fetchone()[0]
            ids.append(self.tok_ids[tok])
        self.db.commit()
        return ids[0], ids[1]

    def unsettled(self, before: float) -> List[Tuple[str, str, int, Optional[float]]]:
        return self.db.execute("select coin, tf, round_ts, price_to_beat from rounds where result is null and end_ts < ? "
                               "and end_ts > ?", (before, before - 6 * 3600)).fetchall()

    def settle(self, coin, tf, start, result, ptb):
        self.db.execute("update rounds set result=coalesce(?, result), result_ts=case when ? is not null then ? "
                        "else result_ts end, price_to_beat=coalesce(?, price_to_beat) where coin=? and tf=? and round_ts=?",
                        (result, result, now(), ptb, coin, tf, start))
        self.db.commit()


DAY_SCHEMA = """
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS quotes (ts_recv REAL, ts_ex REAL, tok INTEGER, bid REAL, ask REAL);
    CREATE TABLE IF NOT EXISTS trades (ts_recv REAL, ts_ex REAL, tok INTEGER, price REAL, size REAL, side TEXT);
    CREATE TABLE IF NOT EXISTS depth (ts REAL, tok INTEGER, bids TEXT, asks TEXT);
    CREATE TABLE IF NOT EXISTS prices (ts_recv REAL, ts_ex REAL, coin TEXT, source TEXT, price REAL);
    CREATE TABLE IF NOT EXISTS events (ts REAL, kind TEXT, detail TEXT);
    CREATE TABLE IF NOT EXISTS health (ts REAL, detail TEXT);
"""
TABLES = ("quotes", "trades", "depth", "prices", "events", "health")


def day_name(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def compress(path: str):
    """Checkpoint, gzip and remove a finished day file (runs in a background thread)."""
    try:
        db = sqlite3.connect(path)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("PRAGMA journal_mode=DELETE")
        db.close()
        with open(path, "rb") as src, gzip.open(path + ".gz.part", "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(path + ".gz.part", path + ".gz")
        os.remove(path)
    except Exception as e:
        print(f"[compress] {path}: {e}", flush=True)


class DayStore:
    """Buffers rows and writes them once a second into the current UTC day's file."""

    def __init__(self, folder: str):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.day, self.db = None, None
        self.buf = {t: [] for t in TABLES}
        self.counts = {t: 0 for t in TABLES}

    def _open(self, day: str):
        if self.db is not None:
            old = os.path.join(self.folder, f"{self.day}.db")
            self.db.close()
            threading.Thread(target=compress, args=(old,), daemon=True).start()
        self.day = day
        self.db = sqlite3.connect(os.path.join(self.folder, f"{day}.db"))
        self.db.executescript(DAY_SCHEMA)

    def add(self, table: str, row: tuple):
        self.buf[table].append(row)

    def flush(self, t: Optional[float] = None, rotate: bool = True):
        t = now() if t is None else t
        if self.db is None or (rotate and self.day != day_name(t)):
            self._open(day_name(t))
        for table, rows in self.buf.items():
            if rows:
                self.db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
                self.counts[table] += len(rows)
                self.buf[table] = []
        self.db.commit()

    def close(self):
        self.flush(rotate=False)                              # into the file that is open; no day switch
        if self.db is not None:
            self.db.close()
            self.db = None


# ------------------------------------------------------------------ recorder
class Recorder:
    def __init__(self, base: str = BASE):
        os.makedirs(base, exist_ok=True)
        self.base = base
        self.rounds = RoundsDB(os.path.join(base, "rounds.db"))
        self.store = DayStore(os.path.join(base, "days"))
        self.assets: Dict[str, Tuple[int, str, str, int]] = {}    # token -> (tok id, coin, tf, round_ts)
        self.ws = None
        self.stop_at: Optional[float] = None
        self.last_quote: Dict[int, Tuple] = {}
        self.last_depth: Dict[int, Tuple] = {}
        self.last_chainlink: Dict[str, float] = {}
        self.last_bn: Dict[str, float] = {}
        self.skipped = 0
        self.msgs = 0
        self.depth_on = True
        self.minute_quotes: Dict[Tuple[str, str], int] = {}
        self.failed_rounds: Dict[Tuple[str, str, int], float] = {}

    def log(self, kind: str, detail: str):
        self.store.add("events", (now(), kind, detail))
        print(f"[{time.strftime('%H:%M:%S', time.gmtime())} UTC] {kind}: {detail}", flush=True)

    def done(self) -> bool:
        return self.stop_at is not None and now() >= self.stop_at

    def wanted(self, t: Optional[float] = None) -> List[Tuple[str, str, int]]:
        t = now() if t is None else t
        out = []
        for tf, (step, _) in TIMEFRAMES.items():
            cur = round_start(tf, t)
            for coin in COINS:
                out += [(coin, tf, cur), (coin, tf, cur + step)]
        return out

    def current_tokens(self) -> List[str]:
        t = now()
        return [tok for tok, (_, coin, tf, r) in self.assets.items() if r <= t < r + TIMEFRAMES[tf][0]]

    async def refresh_assets(self):
        """Subscribe current + next rounds of every market; drop rounds that ended over a minute ago."""
        loop = asyncio.get_running_loop()
        have = {(c, tf, r) for _, c, tf, r in self.assets.values()}
        new_tokens = []
        for key in self.wanted():
            if key in have or now() < self.failed_rounds.get(key, 0):
                continue
            info = await loop.run_in_executor(None, fetch_event, *key)
            if not info:
                self.failed_rounds[key] = now() + 30                 # not listed yet: retry in 30 s
                continue
            up_id, dn_id = self.rounds.add_round(*key, info)
            self.assets[info["up_token"]] = (up_id, *key)
            self.assets[info["down_token"]] = (dn_id, *key)
            new_tokens += [info["up_token"], info["down_token"]]
        if new_tokens and self.ws is not None:
            await self.ws.send(json.dumps({"assets_ids": new_tokens, "operation": "subscribe"}))
        old = [tok for tok, (_, _, tf, r) in self.assets.items() if r + TIMEFRAMES[tf][0] + 60 < now()]
        if old and self.ws is not None:
            await self.ws.send(json.dumps({"assets_ids": old, "operation": "unsubscribe"}))
        for tok in old:
            self.assets.pop(tok, None)

    def quote(self, t_recv, ts_ex, tok_id, coin, tf, bid, ask):
        if self.last_quote.get(tok_id) != (bid, ask):
            self.last_quote[tok_id] = (bid, ask)
            self.store.add("quotes", (t_recv, ts_ex, tok_id, bid, ask))
            self.minute_quotes[(coin, tf)] = self.minute_quotes.get((coin, tf), 0) + 1

    def on_clob(self, msg):
        t_recv = now()
        for m in (msg if isinstance(msg, list) else [msg]):
            et = m.get("event_type")
            ts_ex = float(m["timestamp"]) / 1000.0 if m.get("timestamp") else None
            a = self.assets.get(m.get("asset_id"))
            if et == "best_bid_ask" and a:
                bid = float(m["best_bid"]) if m.get("best_bid") not in (None, "") else None
                ask = float(m["best_ask"]) if m.get("best_ask") not in (None, "") else None
                self.quote(t_recv, ts_ex, a[0], a[1], a[2], bid, ask)
            elif et == "book" and a:
                bids = [float(x["price"]) for x in m.get("bids", [])]
                asks = [float(x["price"]) for x in m.get("asks", [])]
                self.quote(t_recv, ts_ex, a[0], a[1], a[2], max(bids) if bids else None, min(asks) if asks else None)
            elif et == "last_trade_price" and a:
                self.store.add("trades", (t_recv, ts_ex, a[0], float(m["price"]), float(m.get("size") or 0), m.get("side")))
            elif et == "price_change":
                for ch in m.get("price_changes", []):
                    b = self.assets.get(ch.get("asset_id"))
                    if b and ch.get("best_bid") is not None and ch.get("best_ask") is not None:
                        self.quote(t_recv, ts_ex, b[0], b[1], b[2], float(ch["best_bid"]), float(ch["best_ask"]))

    async def clob_loop(self):
        backoff = 1
        while not self.done():
            try:
                async with websockets.connect(CLOB_WS, ping_interval=None, max_size=2 ** 23) as ws:
                    self.ws = ws
                    self.assets = {}
                    self.last_quote = {}
                    await self.refresh_assets()
                    await ws.send(json.dumps({"assets_ids": list(self.assets), "type": "market",
                                              "custom_feature_enabled": True}))
                    self.log("connect", f"Polymarket market stream: {len(self.assets)} tokens")
                    backoff = 1
                    last_ping = last_refresh = now()
                    while not self.done():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            if raw and raw not in ("PONG", "pong"):
                                self.msgs += 1
                                try:
                                    self.on_clob(json.loads(raw))
                                except ValueError:
                                    self.skipped += 1                # non-JSON notice
                        except asyncio.TimeoutError:
                            pass
                        if now() - last_ping >= 10:
                            await ws.send("PING")
                            last_ping = now()
                        if now() - last_refresh >= 5:
                            await self.refresh_assets()
                            last_refresh = now()
            except Exception as e:
                self.ws = None
                self.log("reconnect", f"Polymarket stream: {type(e).__name__}: {e}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def depth_loop(self):
        loop = asyncio.get_running_loop()
        while not self.done():
            t0 = now()
            if self.depth_on:
                free_gb = shutil.disk_usage(self.base).free / 1e9
                if free_gb < MIN_FREE_GB:
                    self.depth_on = False
                    self.log("disk", f"only {free_gb:.1f} GB free: depth sampling stopped")
            toks = self.current_tokens() if self.depth_on else []
            if toks:
                try:
                    books = await loop.run_in_executor(None, fetch_books, toks)
                    for b in books:
                        a = self.assets.get(b.get("asset_id"))
                        if not a:
                            continue
                        lv = top_levels(b)
                        if self.last_depth.get(a[0]) != lv:
                            self.last_depth[a[0]] = lv
                            self.store.add("depth", (now(), a[0], lv[0], lv[1]))
                except Exception as e:
                    self.store.add("events", (now(), "depth_error", f"{type(e).__name__}: {e}"))
            await asyncio.sleep(max(0.0, 1.0 - (now() - t0)))

    async def binance_loop(self):
        backoff = 1
        while not self.done():
            try:
                async with websockets.connect(BINANCE_WS, max_size=2 ** 20) as ws:
                    self.log("connect", "Binance futures book tickers (4 coins)")
                    backoff = 1
                    while not self.done():
                        try:
                            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                        except asyncio.TimeoutError:
                            continue
                        d = m.get("data") or m
                        coin = str(d.get("s", "")).lower().replace("usdt", "")
                        t = now()
                        if coin in COINS and t - self.last_bn.get(coin, 0) >= 0.1:
                            self.store.add("prices", (t, float(d.get("E", 0)) / 1000.0, coin, "binance",
                                                      (float(d["b"]) + float(d["a"])) / 2))
                            self.last_bn[coin] = t
            except Exception as e:
                self.log("reconnect", f"Binance: {type(e).__name__}: {e}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def rtds_loop(self):
        """Chainlink <coin>/USD from Polymarket RTDS: each subscription replays recent one-second points and
        then goes quiet, so re-subscribe every few seconds and keep only points newer than the last per coin."""
        while not self.done():
            try:
                async with websockets.connect(RTDS_WS, ping_interval=None, max_size=2 ** 21) as ws:
                    await ws.send(json.dumps({"action": "subscribe", "subscriptions": [
                        {"topic": "crypto_prices_chainlink", "type": "*"}]}))
                    t0 = now()
                    while not self.done() and now() - t0 < 3:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        for _topic, coin, ts, value in parse_rtds_frame(raw):
                            c = coin.lower()
                            if c in COINS and ts > self.last_chainlink.get(c, 0):
                                self.store.add("prices", (now(), ts, c, "chainlink", float(value)))
                                self.last_chainlink[c] = ts
            except Exception as e:
                self.store.add("events", (now(), "rtds_error", f"{type(e).__name__}: {e}"))
            await asyncio.sleep(2)

    async def results_loop(self):
        """Official results and the late price to beat, for rounds that ended in the last 6 hours."""
        loop = asyncio.get_running_loop()
        while not self.done():
            for coin, tf, start, ptb in self.rounds.unsettled(now() - 20):
                info = await loop.run_in_executor(None, fetch_event, coin, tf, start)
                if info and (info["result"] or info["price_to_beat"]):
                    self.rounds.settle(coin, tf, start, info["result"], info["price_to_beat"])
            await asyncio.sleep(30)

    async def flush_loop(self):
        last = now()
        while not self.done():
            await asyncio.sleep(1.0)
            self.store.flush()
            if now() - last >= 60:
                cur = {(c, tf) for _, c, tf, r in self.assets.values() if r <= now() < r + TIMEFRAMES[tf][0]}
                quiet = sorted(f"{c}-{tf}" for c, tf in cur if not self.minute_quotes.get((c, tf)))
                if quiet:
                    self.store.add("events", (now(), "quiet", "no quote changes in the last minute: " + ", ".join(quiet)))
                c = self.store.counts
                line = (f"msgs {self.msgs} | quotes {c['quotes']} trades {c['trades']} "
                        f"depth {c['depth']} prices {c['prices']} | markets live {len(cur)}/16"
                        + (f" | quiet: {', '.join(quiet)}" if quiet else ""))
                self.store.add("health", (now(), line))
                print(f"[{time.strftime('%H:%M:%S', time.gmtime())} UTC] {line}", flush=True)
                self.minute_quotes = {}
                last = now()

    async def run(self, seconds: Optional[float] = None):
        self.stop_at = now() + seconds if seconds else None
        self.log("start", f"recording {len(COINS)} coins x {len(TIMEFRAMES)} timeframes to {self.base}")
        try:
            await asyncio.gather(self.clob_loop(), self.depth_loop(), self.binance_loop(), self.rtds_loop(),
                                 self.results_loop(), self.flush_loop())
        finally:
            self.log("stop", "recorder stopped")
            self.store.close()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--base", default=BASE)
    a = ap.parse_args(argv)
    rec = Recorder(a.base)
    try:
        asyncio.run(rec.run(a.seconds))
    except KeyboardInterrupt:
        pass
    print("done:", rec.store.counts, flush=True)


if __name__ == "__main__":
    main()
