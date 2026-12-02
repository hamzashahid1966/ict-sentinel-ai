"""
Chainlink Oracle Feed for Polymarket 5-Minute Up/Down markets.

Polymarket resolves these markets on Chainlink's <coin>/USD 60-second TWAP
(see each market's rules: "price according to the TWAP Chainlink data stream").
Binance BTCUSDT is quoted in Tether and sits roughly 0.15% above the USD
reference, so the exchange tape must never be used as the resolution series.

Polymarket's legacy real-time data service (RTDS) still relays the Chainlink
spot and 60-second TWAP series publicly, one point per second per symbol:

    wss://ws-live-data.polymarket.com
    {"action":"subscribe","subscriptions":[
        {"topic":"crypto_prices_chainlink","type":"*"},
        {"topic":"crypto_prices_twap_sixty","type":"*"}]}

Each new subscription first replays the preceding minute as a snapshot frame
(payload.data = [{timestamp, value}, ...]) and then streams update frames
(payload = {symbol, timestamp, value, full_accuracy_value}).

Polymarket has announced this endpoint will be retired in favour of PolyBolt
(wss://ws-live-v2.polymarket.com/ws), which requires CLOB API credentials plus
a Chainlink API key. When that happens this feed goes cold and the analyzer
falls back to the exchange tape with the strike guard still in force.

UPDATE 2026-12-01: RTDS went silent after Polymarket required an explicit price
provider (Nov 30, 2026). The feed now uses PolyBolt (wss://ws-live-v2.polymarket.com/ws)
with CLOB API credentials derived from the wallet key in the environment
(POLYMARKET_PRIVATE_KEY; authentication only, no orders). On Dec 1 the Chainlink BTC
price from PolyBolt matched Polymarket's price to beat to the cent at a round open,
with no Chainlink key; if Polymarket starts requiring one (chainlink_key_required),
that coin falls back to Pyth (~$1 off), and a refused TWAP channel is replaced by our
own 60 s average of the spot points. With no wallet key, the old RTDS loop runs.
"""

import json
import ssl
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

RTDS_URL = "wss://ws-live-data.polymarket.com"
TOPIC_SPOT = "crypto_prices_chainlink"
TOPIC_TWAP = "crypto_prices_twap_sixty"
DEFAULT_COINS = ("BTC", "ETH", "SOL", "XRP")
SYMBOL_MAP = {"btc/usd": "BTC", "eth/usd": "ETH", "sol/usd": "SOL", "xrp/usd": "XRP"}
HISTORY_SECONDS = 300.0
POLYBOLT_URL = "wss://ws-live-v2.polymarket.com/ws"
POLYBOLT_SYMBOL = {"BTC": "btcusd", "ETH": "ethusd", "SOL": "solusd", "XRP": "xrpusd"}
POLYBOLT_COIN = {v: k for k, v in POLYBOLT_SYMBOL.items()}
TWAP_WINDOW = 60.0


def clob_api_creds(client):
    """Existing CLOB API credentials for the client's wallet, or new ones. The method names differ between
    py-clob-client (create_or_derive_api_creds) and py-clob-client-v2 (create_or_derive_api_key)."""
    for name in ("create_or_derive_api_creds", "create_or_derive_api_key"):
        if hasattr(client, name):
            return getattr(client, name)()
    try:
        return client.derive_api_key()
    except Exception:
        return client.create_api_key()


def polybolt_creds_from_env():
    """CLOB API credentials (apiKey, secret, passphrase) for PolyBolt. Never log the result.
    1. POLYBOLT_API_KEY / POLYBOLT_API_SECRET / POLYBOLT_API_PASSPHRASE: keys of a separate, EMPTY wallet used only
       for price data (made by scripts/make_data_wallet.py). Preferred on servers: no wallet key is stored there,
       and API keys alone cannot sign orders.
    2. Else derived from POLYMARKET_PRIVATE_KEY (authentication only; it places no order and moves no money).
    Returns None when neither is configured."""
    import os
    k, s, p = (os.environ.get(n, "").strip() for n in ("POLYBOLT_API_KEY", "POLYBOLT_API_SECRET", "POLYBOLT_API_PASSPHRASE"))
    if k and s and p:
        return {"apiKey": k, "secret": s, "passphrase": p}
    key = (os.environ.get("POLYMARKET_PRIVATE_KEY") or "").strip()
    if not key:
        return None
    if not key.startswith("0x"):
        key = "0x" + key
    try:
        from py_clob_client.client import ClobClient
    except ImportError:
        from py_clob_client_v2 import ClobClient
    funder = (os.environ.get("POLYMARKET_FUNDER_ADDRESS") or "").strip() or None
    st = (os.environ.get("POLYMARKET_SIGNATURE_TYPE") or "").strip()
    sig = int(st) if st.isdigit() else (2 if funder else 0)
    c = ClobClient(host="https://clob.polymarket.com", chain_id=137, key=key, signature_type=sig, funder=funder)
    cr = clob_api_creds(c)
    return {"apiKey": cr.api_key, "secret": cr.api_secret, "passphrase": cr.api_passphrase}


def parse_polybolt_frame(message: str) -> List[Tuple[str, str, float, float, str]]:
    """One PolyBolt data frame -> [(topic, coin, unix_ts, value, source)]; acks and errors give []."""
    try:
        frame = json.loads(message)
    except (ValueError, TypeError):
        return []
    if not isinstance(frame, dict) or "op" in frame:
        return []
    topic = {"price.crypto": TOPIC_SPOT, "price.crypto.twap": TOPIC_TWAP}.get(frame.get("channel"))
    p = frame.get("payload")
    if not topic or not isinstance(p, dict):
        return []
    coin = POLYBOLT_COIN.get(str(p.get("symbol") or "").lower())
    if not coin:
        return []
    src = str(p.get("source") or "")
    out = []
    rows = p["data"] if isinstance(p.get("data"), list) else [p]
    for d in rows:
        if not isinstance(d, dict) or d.get("value") is None:
            continue
        ts = _to_unix_seconds(d.get("timestamp"))
        if ts is None:
            continue
        out.append((topic, coin, ts, float(d["value"]), src))
    return out

Point = Tuple[str, str, float, float]  # (topic, coin, unix_ts, value)


def _normalise_symbol(raw: object) -> str:
    sym = str(raw or "").strip().lower()
    if sym in SYMBOL_MAP:
        return SYMBOL_MAP[sym]
    return sym.split("/")[0].replace("usdt", "").replace("usd", "").upper()


def _to_unix_seconds(ts: object) -> Optional[float]:
    try:
        v = float(ts)
    except (TypeError, ValueError):
        return None
    return v / 1000.0 if v > 1e11 else v


def parse_rtds_frame(message: str) -> List[Point]:
    """
    Parses one RTDS text frame into (topic, coin, unix_ts, value) points.
    Snapshot frames expand to one point per sample; update frames yield one
    point; anything else (PONG, errors, acks) yields an empty list.
    """
    if not message or not message.strip().startswith("{"):
        return []
    try:
        frame = json.loads(message)
    except ValueError:
        return []
    topic = frame.get("topic")
    payload = frame.get("payload")
    if not topic or not isinstance(payload, dict):
        return []
    coin = _normalise_symbol(payload.get("symbol"))
    if not coin:
        return []

    points: List[Point] = []
    data = payload.get("data")
    if isinstance(data, list):
        for sample in data:
            if not isinstance(sample, dict):
                continue
            ts = _to_unix_seconds(sample.get("timestamp"))
            if ts is None or sample.get("value") is None:
                continue
            points.append((topic, coin, ts, float(sample["value"])))
        return points

    if payload.get("value") is not None:
        ts = _to_unix_seconds(payload.get("timestamp") if payload.get("timestamp") is not None else frame.get("timestamp"))
        if ts is None:
            ts = time.time()
        points.append((topic, coin, ts, float(payload["value"])))
    return points


class ChainlinkOracleFeed:
    """
    Background subscriber for Chainlink spot and 60s TWAP via Polymarket RTDS.
    Thread-safe readers return (value, age_seconds); value is None until the
    first real point for that coin has arrived.
    """

    def __init__(self, coins=DEFAULT_COINS, start: bool = True, ping_interval: float = 5.0,
                 creds_provider=polybolt_creds_from_env):
        self.coins = tuple(c.upper() for c in coins)
        self.creds_provider = creds_provider
        self.mode = "rtds"                          # "polybolt" once credentials work
        self._provider = {c: "chainlink" for c in self.coins}   # what we ask PolyBolt for, per coin
        self._spot_src: Dict[str, str] = {}         # who actually produced the latest spot point
        self._twap_refused = False                  # TWAP channel refused: average the spot points ourselves
        self.ping_interval = ping_interval
        self.lock = threading.RLock()
        # coin -> (feed_ts, value, received_at)
        self._spot: Dict[str, Tuple[float, float, float]] = {}
        self._twap: Dict[str, Tuple[float, float, float]] = {}
        self._spot_history: Dict[str, Deque[Tuple[float, float]]] = {c: deque() for c in self.coins}
        self._twap_history: Dict[str, Deque[Tuple[float, float]]] = {c: deque() for c in self.coins}
        self.connected = False
        self.last_message_at: float = 0.0
        self.last_error: str = ""
        self.unavailable_reason: str = ""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        if start:
            self.start()

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_forever, name="ChainlinkOracleFeed", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    # ── ingestion ──────────────────────────────────────────────────────
    def ingest(self, points: List[Point], received_at: Optional[float] = None):
        now = received_at if received_at is not None else time.time()
        with self.lock:
            for pt in points:
                topic, coin, ts, value = pt[:4]
                if topic == TOPIC_SPOT and len(pt) > 4 and pt[4] and coin in self.coins:
                    self._spot_src[coin] = pt[4]
                if coin not in self.coins:
                    continue
                if topic == TOPIC_SPOT:
                    store, hist = self._spot, self._spot_history[coin]
                elif topic == TOPIC_TWAP:
                    store, hist = self._twap, self._twap_history[coin]
                else:
                    continue
                prev = store.get(coin)
                if prev is None or ts >= prev[0]:
                    store[coin] = (ts, value, now)
                hist.append((ts, value))
                cutoff = ts - HISTORY_SECONDS
                while hist and hist[0][0] < cutoff:
                    hist.popleft()
            if points:
                self.last_message_at = now

    # ── readers ────────────────────────────────────────────────────────
    def _read(self, store: Dict[str, Tuple[float, float, float]], coin: str) -> Tuple[Optional[float], float]:
        with self.lock:
            entry = store.get(coin.upper())
        if entry is None:
            return None, float("inf")
        return entry[1], max(0.0, time.time() - entry[2])

    def get_spot(self, coin: str = "BTC") -> Tuple[Optional[float], float]:
        return self._read(self._spot, coin)

    def get_twap(self, coin: str = "BTC") -> Tuple[Optional[float], float]:
        v, age = self._read(self._twap, coin)
        if v is not None and age <= 5.0:
            return v, age
        # No fresh TWAP from the server (refused without a Chainlink key, or Pyth spot): our own
        # 60 s average of the spot points, as old as the newest spot point.
        with self.lock:
            hist = list(self._spot_history.get(coin.upper(), ()))
        spot, spot_age = self.get_spot(coin)
        if spot is None or not hist:
            return v, age
        cutoff = hist[-1][0] - TWAP_WINDOW
        pts = [x for t, x in hist if t >= cutoff]
        return (sum(pts) / len(pts), spot_age) if pts else (v, age)

    def get_spot_at(self, coin: str, ts: float, max_gap: float = 3.0) -> Optional[float]:
        """The spot point closest to second `ts` (within max_gap s), else None."""
        with self.lock:
            hist = list(self._spot_history.get(coin.upper(), ()))
        near = [(abs(t - ts), x) for t, x in hist if abs(t - ts) <= max_gap]
        return min(near)[1] if near else None

    def get_twap_at(self, coin: str, ts: float, max_gap: float = 3.0) -> Optional[float]:
        """The Chainlink 60 s TWAP at second `ts`: Polymarket's price to beat is this value at the round's open
        (Dec 1 12:55 UTC: page $61,241.48 = PolyBolt TWAP $61,241.48; the plain spot was $61,232.78). Falls back to
        our own 60 s average of the spot points when the server TWAP is missing. None if we cannot tell."""
        with self.lock:
            twap = list(self._twap_history.get(coin.upper(), ()))
            spot = list(self._spot_history.get(coin.upper(), ()))
        near = [(abs(t - ts), x) for t, x in twap if abs(t - ts) <= max_gap]
        if near:
            return min(near)[1]
        window = [x for t, x in spot if ts - TWAP_WINDOW <= t <= ts]
        if len(window) >= 30 and any(t <= ts - TWAP_WINDOW + 5 for t, _ in spot):
            return sum(window) / len(window)
        return None

    def get_spot_series(self, coin: str, since: float) -> List[Tuple[float, float]]:
        """Spot points (source timestamp, price) from `since` on, oldest first: one a second from PolyBolt."""
        with self.lock:
            return [(t, x) for t, x in self._spot_history.get(coin.upper(), ()) if t >= since]

    def spot_source(self, coin: str = "BTC") -> str:
        """'chainlink' (what Polymarket settles on) or 'pyth' (fallback), from the latest spot point."""
        with self.lock:
            return self._spot_src.get(coin.upper(), "chainlink")

    def is_fresh(self, coin: str = "BTC", max_age: float = 5.0) -> bool:
        s, sa = self.get_spot(coin)
        t, ta = self.get_twap(coin)
        return s is not None and t is not None and sa <= max_age and ta <= max_age

    def get_twap_history(self, coin: str = "BTC") -> List[Tuple[float, float]]:
        with self.lock:
            return list(self._twap_history.get(coin.upper(), ()))

    def status(self) -> Dict[str, object]:
        with self.lock:
            return {
                "connected": self.connected,
                "last_message_age": (time.time() - self.last_message_at) if self.last_message_at else None,
                "last_error": self.last_error,
                "unavailable_reason": self.unavailable_reason,
                "mode": self.mode,
                "spot_sources": dict(self._spot_src),
                "coins_with_data": sorted(set(self._spot) & set(self._twap)),
            }

    # ── websocket loop ─────────────────────────────────────────────────
    def _run_forever(self):
        try:
            import asyncio
            import websockets  # noqa: F401
        except ImportError as e:
            self.unavailable_reason = f"websockets package missing ({e}); Chainlink feed disabled."
            return
        asyncio.run(self._loop_polybolt())

    async def _loop_polybolt(self):
        """PolyBolt: authenticate with CLOB API credentials, then stream Chainlink (or Pyth) spot and TWAP."""
        import asyncio
        import websockets

        creds, tries, backoff = None, 0, 2.0
        while not self._stop.is_set():
            if creds is None:
                try:
                    creds = await asyncio.to_thread(self.creds_provider) if self.creds_provider else None
                except Exception as e:
                    creds = None
                    self.last_error = f"PolyBolt credentials: {type(e).__name__}"
                if creds is None:
                    tries += 1
                    if self.creds_provider is None or tries >= 3 or not self.last_error.startswith("PolyBolt"):
                        self.unavailable_reason = "no Polymarket API credentials for PolyBolt; using the legacy RTDS feed"
                        self.mode = "rtds"
                        await self._loop()
                        return
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue
            self.mode = "polybolt"
            try:
                async with websockets.connect(POLYBOLT_URL, ssl=ssl.create_default_context(), open_timeout=10) as ws:
                    await ws.send(json.dumps({"op": "auth", "rid": "auth", "auth": creds}))
                    subscribed = False
                    while not self._stop.is_set():
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=self.ping_interval)
                        except asyncio.TimeoutError:
                            if subscribed and self.last_message_at and time.time() - self.last_message_at > 30:
                                raise ConnectionError("no PolyBolt data for 30s; reconnecting")
                            continue
                        if isinstance(msg, bytes):
                            msg = msg.decode("utf-8", "replace")
                        frame = json.loads(msg) if msg.lstrip().startswith("{") else {}
                        op = frame.get("op")
                        if op == "authed" and not subscribed:
                            await ws.send(json.dumps({"op": "subscribe", "rid": "subs",
                                                      "subscriptions": self._polybolt_subscriptions()}))
                            subscribed, backoff = True, 2.0
                            self.connected = True
                        elif op == "error":
                            code, ch = frame.get("code"), frame.get("channel")
                            if code == "auth_invalid":
                                creds = None
                                raise ConnectionError("PolyBolt rejected the credentials")
                            if code == "chainlink_key_required":
                                # Chainlink now needs a key: Pyth spot, our own TWAP. A fresh connection
                                # is the documented way out of this state.
                                if ch == "price.crypto.twap":
                                    self._twap_refused = True
                                for c in self.coins:
                                    self._provider[c] = "pyth"
                                raise ConnectionError("Chainlink key required; switching to Pyth")
                            self.last_error = f"PolyBolt error {code} on {ch}"
                        elif op is None:
                            self.ingest(parse_polybolt_frame(msg))
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            finally:
                self.connected = False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    def _polybolt_subscriptions(self) -> List[Dict[str, object]]:
        subs = []
        for c in self.coins:
            sym = POLYBOLT_SYMBOL.get(c)
            if not sym:
                continue
            subs.append({"channel": "price.crypto", "filter": {"symbol": sym, "provider": self._provider[c]}})
            if not self._twap_refused and self._provider[c] == "chainlink":
                subs.append({"channel": "price.crypto.twap",
                             "filter": {"symbol": sym, "window_seconds": 60, "provider": "chainlink"}})
        return subs

    async def _loop(self):
        import asyncio
        import websockets

        backoff = 2.0
        verify_tls = True
        subscribe_frame = json.dumps({
            "action": "subscribe",
            "subscriptions": [{"topic": TOPIC_SPOT, "type": "*"}, {"topic": TOPIC_TWAP, "type": "*"}],
        })
        while not self._stop.is_set():
            ctx = ssl.create_default_context() if verify_tls else ssl._create_unverified_context()
            try:
                try:
                    conn = websockets.connect(RTDS_URL, ssl=ctx, open_timeout=10, proxy=None)
                except TypeError:  # older websockets without the proxy kwarg
                    conn = websockets.connect(RTDS_URL, ssl=ctx, open_timeout=10)
                async with conn as ws:
                    await ws.send(subscribe_frame)
                    self.connected = True
                    backoff = 2.0
                    last_ping = time.time()
                    while not self._stop.is_set():
                        if time.time() - last_ping >= self.ping_interval:
                            await ws.send("PING")
                            last_ping = time.time()
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=self.ping_interval)
                        except asyncio.TimeoutError:
                            if self.last_message_at and time.time() - self.last_message_at > 30:
                                raise ConnectionError("no RTDS data for 30s; reconnecting")
                            continue
                        if isinstance(msg, bytes):
                            msg = msg.decode("utf-8", "replace")
                        self.ingest(parse_rtds_frame(msg))
            except ssl.SSLError as e:
                self.last_error = f"TLS: {e}"
                verify_tls = False
            except Exception as e:  # network errors, server closes, policy closes
                self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            finally:
                self.connected = False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)
