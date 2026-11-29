"""
Live side-by-side PAPER test of two exits for the trend rule (research only; places no orders and does not
touch the running bot).

Entry (same as the local bot): about 10 s into each BTC 5-minute round, take the side that won the previous
round; buy $1 at its best ask if that is 50-85c. The same entry is then managed two ways:
  CASH-OUT  sell when the bid is worth +40% on the stake after fees; in the last 60 s sell if the bid is
            under 30c; otherwise hold to the result (exactly the local bot's rule)
  HOLD      hold to the result, no early sale
Prices come from Polymarket's live order-book stream. Fee 0.07 * p * (1 - p) per share on buys and sells.
Each round prints both results and running totals; rounds are logged to real_data/pm_ws/exit_compare.csv.

Usage:  python3 -m research.pm_exit_compare            (Ctrl-C to stop)
        python3 -m research.pm_exit_compare --rounds 5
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
LOG = os.path.join(ROOT, "real_data", "pm_ws", "exit_compare.csv")
CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
ROUND, FEE = 300, 0.07
ENTRY_AT, MIN_PX, MAX_PX, TP, LATE_SEC, LATE_PX = 10, 0.50, 0.85, 0.40, 60, 0.30


def fee(p, n):
    return n * FEE * p * (1 - p)


def hms(t=None):
    return time.strftime("%H:%M:%S", time.gmtime(t if t is not None else time.time()))


def gamma_round(round_ts):
    url = f"https://gamma-api.polymarket.com/events?slug=btc-updown-5m-{round_ts}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-lab"}), timeout=15) as r:
            m = json.loads(r.read())[0]["markets"][0]
        outcomes, tokens = json.loads(m["outcomes"]), json.loads(m["clobTokenIds"])
        prices = [float(x) for x in json.loads(m["outcomePrices"])]
        up_i = outcomes.index("Up")
        winner = ("UP" if prices[up_i] > 0.5 else "DOWN") if (m.get("closed") and max(prices) >= 0.99) else None
        return {"UP": tokens[up_i], "DOWN": tokens[outcomes.index("Down")], "winner": winner}
    except Exception:
        return None


class Compare:
    def __init__(self, max_rounds=None):
        self.top = {}
        self.ws = None
        self.tokens = []
        self.max_rounds = max_rounds
        self.done_rounds = 0
        self.tot = {"CASH-OUT": 0.0, "HOLD": 0.0}
        self.trades = 0
        self.stop = False

    def say(self, s):
        print(f"[{hms()}] {s}", flush=True)

    def on_msg(self, msg):
        for m in (msg if isinstance(msg, list) else [msg]):
            et = m.get("event_type")
            if et == "best_bid_ask":
                self.top[m["asset_id"]] = (float(m["best_bid"]), float(m["best_ask"]))
            elif et == "book":
                b = [float(x["price"]) for x in m.get("bids", [])]
                a = [float(x["price"]) for x in m.get("asks", [])]
                if b and a:
                    self.top[m["asset_id"]] = (max(b), min(a))
            elif et == "price_change":
                for ch in m.get("price_changes", []):
                    if ch.get("best_bid") is not None and ch.get("best_ask") is not None:
                        self.top[ch["asset_id"]] = (float(ch["best_bid"]), float(ch["best_ask"]))

    async def stream(self):
        while not self.stop:
            if not self.tokens:
                await asyncio.sleep(0.5)
                continue
            try:
                async with websockets.connect(CLOB_WS, ping_interval=None, max_size=2 ** 22) as ws:
                    self.ws = ws
                    await ws.send(json.dumps({"assets_ids": list(self.tokens), "type": "market", "custom_feature_enabled": True}))
                    last_ping = time.time()
                    while not self.stop:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            if raw and raw not in ("PONG", "pong"):
                                try:
                                    self.on_msg(json.loads(raw))
                                except ValueError:
                                    pass
                        except asyncio.TimeoutError:
                            pass
                        if time.time() - last_ping >= 10:
                            await ws.send("PING")
                            last_ping = time.time()
            except Exception as e:
                self.ws = None
                self.say(f"price stream reconnecting ({type(e).__name__})")
                await asyncio.sleep(2)

    async def watch(self, toks):
        for t in (toks["UP"], toks["DOWN"]):
            if t not in self.tokens:
                self.tokens.append(t)
        if self.ws is not None:
            try:
                await self.ws.send(json.dumps({"assets_ids": [toks["UP"], toks["DOWN"]], "operation": "subscribe"}))
            except Exception:
                pass

    async def previous_winner(self, r):
        loop = asyncio.get_running_loop()
        for _ in range(20):
            info = await loop.run_in_executor(None, gamma_round, r - 300)
            if info:
                if info.get("winner"):
                    return info["winner"]
                up = self.top.get(info["UP"])
                if up and (up[0] >= 0.95 or up[1] <= 0.05):
                    return "UP" if up[0] >= 0.95 else "DOWN"
            await asyncio.sleep(1)
        return None

    async def play(self, r, toks):
        await asyncio.sleep(max(0.0, r + ENTRY_AT - time.time()))
        prev = await self.previous_winner(r)
        side_tok = toks.get(prev) if prev else None
        q = self.top.get(side_tok) if side_tok else None
        if not prev or not q:
            self.say(f"round {hms(r)}: previous result or prices not available, skipped")
            return None
        px = q[1]
        if not MIN_PX <= px <= MAX_PX:
            self.say(f"round {hms(r)}: previous winner {prev} costs {px * 100:.0f}c (outside 50-85c), no trade")
            return None
        n = 1.0 / px
        cost = 1.0 + fee(px, n)
        self.say(f"round {hms(r)}: previous winner {prev} -> BUY {prev} at {px * 100:.0f}c ($1, {n:.2f} shares) "
                 f"for both CASH-OUT and HOLD")
        cash = None
        while time.time() < r + ROUND:
            b = (self.top.get(side_tok) or (0.0, 0.0))[0]
            if cash is None and b > 0:
                val = n * b - fee(b, n)
                rem = r + ROUND - time.time()
                if val - cost >= TP:
                    cash = (val - cost, f"cashed out at {b * 100:.0f}c (+40% reached)")
                elif rem <= LATE_SEC and b < LATE_PX:
                    cash = (val - cost, f"sold at {b * 100:.0f}c in the last minute (under 30c)")
                if cash:
                    self.say(f"   CASH-OUT {cash[1]}: {cash[0]:+.2f}$ (HOLD keeps holding)")
            await asyncio.sleep(0.2)
        return prev, px, n, cost, cash

    async def settle(self, r, toks, entry):
        prev, px, n, cost, cash = entry
        winner = None
        for _ in range(24):
            info = await asyncio.get_running_loop().run_in_executor(None, gamma_round, r)
            if info and info.get("winner"):
                winner = info["winner"]
                break
            up = self.top.get(toks["UP"])
            if up and (up[0] >= 0.95 or up[1] <= 0.05):
                winner = "UP" if up[0] >= 0.95 else "DOWN"
                break
            await asyncio.sleep(5)
        if winner is None:
            self.say(f"round {hms(r)}: result unknown, not counted")
            return
        hold = n * (1.0 if winner == prev else 0.0) - cost
        cashout = cash[0] if cash else hold
        self.tot["CASH-OUT"] += cashout
        self.tot["HOLD"] += hold
        self.trades += 1
        self.say(f"ROUND {hms(r)} result {winner} | bought {prev} at {px * 100:.0f}c | CASH-OUT {cashout:+.2f}$ | "
                 f"HOLD {hold:+.2f}$ || totals after {self.trades} trades: CASH-OUT {self.tot['CASH-OUT']:+.2f}$ "
                 f"vs HOLD {self.tot['HOLD']:+.2f}$")
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        new = not os.path.exists(LOG)
        with open(LOG, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["round_ts", "bought", "price", "winner", "cashout_pnl", "cashout_how", "hold_pnl"])
            w.writerow([r, prev, px, winner, round(cashout, 4), cash[1] if cash else "held to result", round(hold, 4)])

    async def driver(self):
        self.say("exit comparison started (paper, no orders). Same entry, two exits: CASH-OUT vs HOLD.")
        tasks = []
        r = int(time.time()) // ROUND * ROUND + ROUND          # first full round from now
        while not self.stop:
            loop = asyncio.get_running_loop()
            toks = None
            while toks is None:
                toks = await loop.run_in_executor(None, gamma_round, r)
                if toks is None:
                    await asyncio.sleep(5)
            prev_toks = await loop.run_in_executor(None, gamma_round, r - 300)
            if prev_toks:
                await self.watch(prev_toks)
            await self.watch(toks)
            await asyncio.sleep(max(0.0, r - time.time()))
            entry = await self.play(r, toks)
            self.done_rounds += 1
            if entry:
                tasks.append(asyncio.create_task(self.settle(r, toks, entry)))
            if self.max_rounds and self.done_rounds >= self.max_rounds:
                await asyncio.gather(*tasks)
                self.stop = True
            r += ROUND                                           # the very next round, none skipped

    async def run(self):
        await asyncio.gather(self.stream(), self.driver())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=None)
    a = ap.parse_args(argv)
    try:
        asyncio.run(Compare(a.rounds).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
