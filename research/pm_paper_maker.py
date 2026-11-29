"""
Live PAPER market maker for Polymarket BTC 5-minute rounds. Places NO orders: it watches the live order
book and BTC price, pretends to rest bids, and prints what would have happened.

PRE-REGISTERED 2026-11-26, before the first run. Per round:
  POST     60 s into the round: bid 5 shares on Up at the best Up bid and 5 shares on Down at the best Down
           bid (if the two add up to under $1, a fill on both locks the difference whatever wins).
  FILL     strict: a bid fills when the other side of the book reaches it (best ask <= our price), i.e. a
           seller is willing to trade at our price. Fills are at our price; makers pay no fee.
  CANCEL   fast: while a bid is unfilled, if BTC (Binance, live) moves $15 or more since it was posted,
           cancel the unfilled bids and re-post at the new best prices 2 s later. When one side has filled,
           the other bid stays up (it would complete the pair). No new posts in the last 30 s; unfilled
           bids are cancelled 15 s before the close.
  SETTLE   at the close by the round's result (Polymarket's winner when known, else the final book).
Everything is logged to real_data/pm_ws/paper_maker.csv; the terminal shows each step and a running total.

Usage:  python3 -m research.pm_paper_maker            (Ctrl-C to stop)
        python3 -m research.pm_paper_maker --rounds 2 (stop after 2 rounds)
"""

import argparse
import asyncio
import csv
import json
import os
import time
import urllib.request

import websockets

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "real_data", "pm_ws", "paper_maker.csv")
CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
BINANCE_WS = "wss://fstream.binance.com/ws/btcusdt@bookTicker"
ROUND, SHARES = 300, 5.0
POST_AT, LAST_POST, CANCEL_AT = 60, 270, 285          # seconds into the round
MOVE_CANCEL, REPOST_DELAY = 15.0, 2.0


def hms(t=None):
    return time.strftime("%H:%M:%S", time.gmtime(t if t is not None else time.time()))


def gamma_round(round_ts):
    url = f"https://gamma-api.polymarket.com/events?slug=btc-updown-5m-{round_ts}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-lab"}), timeout=15) as r:
            m = json.loads(r.read())[0]["markets"][0]
        outcomes, tokens = json.loads(m["outcomes"]), json.loads(m["clobTokenIds"])
        prices = [float(x) for x in json.loads(m["outcomePrices"])]
        up_i, dn_i = outcomes.index("Up"), outcomes.index("Down")
        winner = None
        if m.get("closed") and max(prices) >= 0.99:
            winner = "UP" if prices[up_i] > 0.5 else "DOWN"
        return {"UP": tokens[up_i], "DOWN": tokens[dn_i], "winner": winner}
    except Exception:
        return None


class Quote:
    def __init__(self, side, price, t, btc):
        self.side, self.price, self.t, self.btc = side, price, t, btc
        self.filled_at = None


class PaperMaker:
    def __init__(self, max_rounds=None):
        self.top = {}                      # token -> (bid, ask)
        self.btc = None
        self.token_side = {}               # token -> (round_ts, "UP"/"DOWN")
        self.ws = None
        self.max_rounds = max_rounds
        self.rounds_done = 0
        self.total = 0.0
        self.wins = self.losses = 0
        self.stop = False

    def say(self, text):
        print(f"[{hms()}] {text}", flush=True)

    # ---------------------------------------------------------------- feeds
    def on_clob(self, msg):
        for m in (msg if isinstance(msg, list) else [msg]):
            et = m.get("event_type")
            if et == "best_bid_ask":
                self.top[m["asset_id"]] = (float(m["best_bid"]), float(m["best_ask"]))
            elif et == "book":
                bids = [float(x["price"]) for x in m.get("bids", [])]
                asks = [float(x["price"]) for x in m.get("asks", [])]
                if bids and asks:
                    self.top[m["asset_id"]] = (max(bids), min(asks))
            elif et == "price_change":
                for ch in m.get("price_changes", []):
                    if ch.get("best_bid") is not None and ch.get("best_ask") is not None:
                        self.top[ch["asset_id"]] = (float(ch["best_bid"]), float(ch["best_ask"]))

    async def clob_loop(self):
        while not self.stop:
            try:
                async with websockets.connect(CLOB_WS, ping_interval=None, max_size=2 ** 22) as ws:
                    self.ws = ws
                    toks = list(self.token_side)
                    await ws.send(json.dumps({"assets_ids": toks, "type": "market", "custom_feature_enabled": True}))
                    last_ping = time.time()
                    while not self.stop:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            if raw and raw not in ("PONG", "pong"):
                                try:
                                    self.on_clob(json.loads(raw))
                                except ValueError:
                                    pass
                        except asyncio.TimeoutError:
                            pass
                        if time.time() - last_ping >= 10:
                            await ws.send("PING")
                            last_ping = time.time()
            except Exception as e:
                self.ws = None
                self.say(f"order-book stream reconnecting ({type(e).__name__})")
                await asyncio.sleep(2)

    async def binance_loop(self):
        while not self.stop:
            try:
                async with websockets.connect(BINANCE_WS, max_size=2 ** 20) as ws:
                    while not self.stop:
                        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                        self.btc = (float(m["b"]) + float(m["a"])) / 2
            except Exception as e:
                self.say(f"BTC stream reconnecting ({type(e).__name__})")
                await asyncio.sleep(2)

    async def subscribe(self, tokens):
        if self.ws is not None:
            try:
                await self.ws.send(json.dumps({"assets_ids": tokens, "operation": "subscribe"}))
            except Exception:
                pass

    # ---------------------------------------------------------------- one round
    async def play_round(self, r, toks):
        up_tok, dn_tok = toks["UP"], toks["DOWN"]
        quotes = {}
        posted = False
        repost_at = None
        while time.time() < r + ROUND:
            t = time.time()
            sec = t - r
            up = self.top.get(up_tok)
            dn = self.top.get(dn_tok)
            # fills: strict, the best ask reaches our bid
            for side, q in quotes.items():
                if q.filled_at is None:
                    book = up if side == "UP" else dn
                    ask = book[1] if book else None
                    if ask is not None and ask <= q.price + 1e-9:
                        q.filled_at = t
                        self.say(f"{side} bid FILLED at {q.price * 100:.0f}c (BTC {self.btc:,.0f})")
            filled = [s for s, q in quotes.items() if q.filled_at is not None]
            # fast cancel / re-post while nothing has filled
            if posted and not filled and self.btc and sec < LAST_POST:
                moved = max(abs(self.btc - q.btc) for q in quotes.values()) if quotes else 0
                if moved >= MOVE_CANCEL:
                    self.say(f"BTC moved ${moved:,.0f}: cancelled both bids, re-posting in {REPOST_DELAY:.0f}s")
                    quotes, posted, repost_at = {}, False, t + REPOST_DELAY
            # post
            if not posted and up and dn and sec >= POST_AT and sec < LAST_POST and (repost_at is None or t >= repost_at):
                ub, db = up[0], dn[0]
                if 0 < ub < 1 and 0 < db < 1:
                    quotes = {"UP": Quote("UP", ub, t, self.btc), "DOWN": Quote("DOWN", db, t, self.btc)}
                    posted, repost_at = True, None
                    self.say(f"posted Up {ub * 100:.0f}c / Down {db * 100:.0f}c ({SHARES:g} shares each; "
                             f"both filling locks {max(0.0, 1 - ub - db) * 100:.0f}c a share) | BTC {self.btc:,.0f}")
            # pre-close cancel of anything unfilled
            if sec >= CANCEL_AT and quotes:
                for side in [s for s, q in quotes.items() if q.filled_at is None]:
                    self.say(f"cancelled unfilled {side} bid before the close")
                    del quotes[side]
            await asyncio.sleep(0.1)
        return quotes

    async def settle(self, r, toks, quotes):
        held = {s: q for s, q in quotes.items() if q.filled_at is not None}
        winner = None
        for _ in range(12):                                   # Polymarket's result, up to ~2 minutes
            info = await asyncio.get_running_loop().run_in_executor(None, gamma_round, r)
            if info and info.get("winner"):
                winner = info["winner"]
                break
            up = self.top.get(toks["UP"])
            if up and (up[0] >= 0.95 or up[1] <= 0.05):
                winner = "UP" if up[0] >= 0.95 else "DOWN"
                break
            await asyncio.sleep(10)
        pnl = sum(SHARES * ((1.0 if winner == s else 0.0) - q.price) for s, q in held.items()) if winner else 0.0
        kind = "pair (both filled)" if len(held) == 2 else ("one side" if held else "no fill")
        self.total += pnl
        if pnl > 1e-9:
            self.wins += 1
        elif pnl < -1e-9:
            self.losses += 1
        self.rounds_done += 1
        self.say(f"ROUND {hms(r)}-{hms(r + ROUND)} result {winner or 'unknown'} | {kind} | "
                 f"P&L {pnl:+.2f}$ | running total {self.total:+.2f}$ over {self.rounds_done} rounds "
                 f"({self.wins} up / {self.losses} down)")
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        new = not os.path.exists(LOG)
        with open(LOG, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["round_ts", "winner", "kind", "up_price", "up_filled", "down_price", "down_filled", "pnl"])
            w.writerow([r, winner, kind,
                        quotes.get("UP").price if "UP" in quotes else "", "UP" in held,
                        quotes.get("DOWN").price if "DOWN" in quotes else "", "DOWN" in held, round(pnl, 4)])

    async def driver(self):
        self.say("paper market maker started (no real orders). Waiting for the next round...")
        pending = []
        while not self.stop:
            r = int(time.time()) // ROUND * ROUND + ROUND          # always start on a fresh round
            toks = None
            while toks is None and not self.stop:
                toks = await asyncio.get_running_loop().run_in_executor(None, gamma_round, r)
                if toks is None:
                    await asyncio.sleep(5)
            for side in ("UP", "DOWN"):
                self.token_side[toks[side]] = (r, side)
            await self.subscribe([toks["UP"], toks["DOWN"]])
            await asyncio.sleep(max(0.0, r - time.time()))
            self.say(f"--- round {hms(r)}-{hms(r + ROUND)} UTC started ---")
            quotes = await self.play_round(r, toks)
            pending.append(asyncio.create_task(self.settle(r, toks, quotes)))
            if self.max_rounds and len(pending) >= self.max_rounds:
                await asyncio.gather(*pending)
                self.stop = True

    async def run(self):
        await asyncio.gather(self.clob_loop(), self.binance_loop(), self.driver())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=None)
    a = ap.parse_args(argv)
    try:
        asyncio.run(PaperMaker(a.rounds).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
