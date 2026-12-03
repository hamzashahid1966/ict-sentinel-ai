"""SURE paper bot for Polymarket's 5-minute rounds (user's go-ahead 2026-12-02): trade only when the price is
clearly below our own chance for that side, at any moment from 270 s to 60 s before the close.

RULE (fixed before testing on new rounds)
  CHANCE   Polymarket settles on the Chainlink 60 s TWAP at the close. With tau seconds left (tau >= 60) that final
           price ~ Normal(S, (sigma * sqrt(tau - 40))^2): S = the coin now, sigma = RMS of its 1-second moves over
           the last 5 minutes. P(UP) = Phi((S - K) / sd), K = the round's price to beat.
  ENTRY    from 270 s to 60 s left, checked about 3 times a second: buy $10 of a side when our chance >= 80% and
           its ask <= our chance - 10c (and <= 97c). Skip the side if its ask fell 5c or more in the last 5 s
           (the market is selling it right now - it may know something). One trade per round.
  EXIT     none: hold to Polymarket's result.  COSTS taker fee rate*p*(1-p)/share (BTC 0.05, ETH 0.01).
WHY  research/pm_sure_trade_test.py, pm_sure_trade_robust.py, pm_sure_trade_window_test.py on the recorded books
     (Nov 27 - Dec 2, 4 coins): the model is well calibrated (says 81% -> 83% won, 98% -> 98%). The rule won
     78-87% while paying ~73c (+$0.72 to +$1.79 a $10 trade, t = 2.6 to 4.5) in each window, and in both halves of
     the data. Signals right after our side's price fell 5c+ won only ~73% (break-even), so they are skipped.
     THE CATCH: the price catches up within 1-2 s (1 s late: +$0.20 to +$0.60; 2 s late about zero on BTC; ETH
     holds a little longer). So this is a speed test: each trade records the ask 1 s and 2 s after the buy.
DATA S = the last Chainlink price (the series Polymarket settles on) plus Binance's move since that Chainlink print
     (Chainlink runs ~2 s behind Binance). sigma from the Chainlink 1-second series divided by 0.9 (Chainlink reads
     0.83-0.97x Binance's speed). K = Polymarket's priceToBeat, else the bot's own Chainlink TWAP at the open.
     Asks come from the live order-book stream (~0.1 s old) when it is up, else the REST book (1-3 s old).
Pass/fail decided in advance: after ~150 trades (BTC and ETH together), money per trade > 0 with win rate at least
3 points above break-even AND the ask 1 s after our buy on average still below our chance - else drop it.
"""
import collections
import math
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .late_fav import LateFavBot
from .round_analyzer import best_levels
from .trend_15m import fee

Phi = lambda z: 0.5 * (1 + math.erf(z / math.sqrt(2)))


class SureBot(LateFavBot):
    MIN_CHANCE = 0.80
    MARGIN = 0.10
    MAX_ASK = 0.97
    DROP = 0.05
    TICK_S = 0.3

    def __init__(self, analyzer, activity_callback=None, *, coin: str = "BTC", tag: str = "SURE",
                 log_cat: str = "5M_SURE", stake: float = 10.0, bankroll: float = 200.0,
                 enabled: bool = True, auto_start: bool = True):
        super().__init__(analyzer, activity_callback, stake=stake, bankroll=bankroll, fav_min=0.0, fav_max=self.MAX_ASK,
                         window_start=270, window_end=60, enabled=enabled, auto_start=auto_start,
                         tag=tag, log_cat=log_cat, coin=coin)
        self.meta: Dict[int, Dict[str, Any]] = {}                 # round -> token ids, price to beat
        self.asks = {"UP": collections.deque(maxlen=60), "DOWN": collections.deque(maxlen=60)}
        self.last_view: Optional[Dict[str, Any]] = None

    def _loop(self):
        while True:
            try:
                self.tick()
            except Exception:
                pass
            time.sleep(self.TICK_S)

    # ---------------------------------------------------------------- inputs
    def _round_meta(self, r: int) -> Optional[Dict[str, Any]]:
        mt = self.meta.get(r)
        if mt and mt.get("tokens") and mt.get("K"):
            return mt
        m = self._market(r)
        if not m.get("found"):
            return None
        toks = m.get("clob_token_ids") or []
        K = m.get("price_to_beat")
        if not K:
            feed = getattr(self.analyzer, "feed", None)
            try:
                K = feed.get_oracle_twap_at(self.coin, r) if feed is not None else None
            except Exception:
                K = None
        mt = {"tokens": [str(t) for t in toks[:2]] if len(toks) >= 2 else None, "K": K,
              "K_source": "polymarket" if m.get("price_to_beat") else "own twap"}
        self.meta[r] = mt
        for old in sorted(self.meta)[:-5]:
            del self.meta[old]
        return mt if mt["tokens"] and mt["K"] else None

    def _asks_now(self, mt: Dict[str, Any]) -> Optional[Dict[str, float]]:
        out = {}
        for side, tok in zip(("UP", "DOWN"), mt["tokens"]):
            try:
                book = self.analyzer._fetch_clob_book(tok)
                _, a = best_levels(book) if book else (None, None)
            except Exception:
                a = None
            if a is None:
                return None
            out[side] = float(a)
        return out

    def chance_up(self, now: float, K: float, tau: float) -> Optional[Dict[str, float]]:
        feed = getattr(self.analyzer, "feed", None)
        if feed is None or tau < 60:
            return None
        try:
            series = feed.get_oracle_series(self.coin, now - 300) or []
        except Exception:
            series = []
        series = [x for x in series if x[0] <= now]
        sig = self._rms_1s(series, now - 300)
        if sig is None or sig <= 0 or not series:
            return None
        sig /= 0.9
        t_cl, cl = series[-1]
        S = cl
        try:
            b_now = float(feed.get_price(self.coin))
            b_then = feed.get_price_at(self.coin, t_cl, 3.0)
            if b_now > 0 and b_then:
                S = cl + (b_now - b_then)
        except Exception:
            pass
        sd = sig * math.sqrt(tau - 40)
        return {"up": Phi((S - K) / sd), "S": S, "K": K, "sigma": sig, "tau": tau}

    # ---------------------------------------------------------------- one tick
    def _maybe_enter(self, now: float):
        r = int(now) // self.ROUND_S * self.ROUND_S
        tau = r + self.ROUND_S - now
        if r in self.decided_rounds or tau > self.window_start:
            return
        if tau < self.window_end:
            self.decided_rounds.add(r)
            return
        mt = self._round_meta(r)
        if not mt:
            return
        asks = self._asks_now(mt)
        ch = self.chance_up(now, float(mt["K"]), tau)
        if not asks or not ch:
            return
        for side in ("UP", "DOWN"):
            dq = self.asks[side]
            if dq and dq[-1][2] != r:
                dq.clear()
            dq.append((now, asks[side], r))
        self.last_view = {"round_ts": r, "tau": round(tau), "chance_up": round(ch["up"], 3),
                          "ask_up": asks["UP"], "ask_down": asks["DOWN"], "K": ch["K"], "S": round(ch["S"], 4)}
        for side, chance in (("UP", ch["up"]), ("DOWN", 1 - ch["up"])):
            a = asks[side]
            if chance < self.MIN_CHANCE or a > self.MAX_ASK or a > chance - self.MARGIN:
                continue
            old = [x[1] for x in self.asks[side] if now - 5.5 <= x[0] <= now - 4.5]
            if old and old[0] - a >= self.DROP - 1e-9:
                continue                                         # its price is falling fast: the market may know
            self._buy(r, side, a, chance, ch, now)
            return

    def _buy(self, r: int, side: str, px: float, chance: float, ch: Dict[str, float], now: float):
        self.decided_rounds.add(r)
        for old in sorted(self.decided_rounds)[:-50]:
            self.decided_rounds.discard(old)
        shares = self.stake / px
        commission = fee(shares, px, self.FEE_RATE)
        if self.stake + commission > self.balance:
            self._log(f"{self.TAG}: not enough paper balance", f"Need ${self.stake + commission:.2f}, have ${self.balance:.2f}.",
                      "warning")
            return
        left = int(r + self.ROUND_S - now)
        self.balance -= self.stake + commission
        self.fees_paid += commission
        self.active = {"round_ts": r, "side": side, "entry": round(px, 3), "shares": shares, "cost": self.stake,
                       "commission": commission, "half_sold": False, "banked": 0.0,
                       "opened": datetime.now(timezone.utc).isoformat(), "notes": [], "market": None,
                       "bought_at": now,
                       "snapshot": {"shares": shares, "cost": self.stake, "commission": commission,
                                    "chance": round(chance, 3), "seconds_left": left, "price_to_beat": ch["K"],
                                    "coin_now": round(ch["S"], 4), "sigma": round(ch["sigma"], 4),
                                    "ask_after_1s": None, "ask_after_2s": None},
                       "why": f"{left} s before the close our chance for {side} was {chance * 100:.0f}% (coin "
                              f"{ch['S']:,.2f} vs price to beat {ch['K']:,.2f}) but it cost only {px * 100:.0f}c; "
                              f"the rule buys when the price is 10c+ below our chance and holds to the result."}
        self._log(f"{self.TAG}: BUY {side} @ {px * 100:.0f}c (chance {chance * 100:.0f}%)",
                  f"{left} s left; coin {ch['S']:,.2f} vs price to beat {ch['K']:,.2f}. {shares:.2f} shares, "
                  f"fee ${commission:.3f}. Held to the result.", "accent")
        self._record_volume(now)

    def _speed_check(self, now: float):
        t = self.active
        if not t or "bought_at" not in t:
            return
        snap = t["snapshot"]
        mt = self.meta.get(t["round_ts"])
        if not mt or not mt.get("tokens"):
            return
        for k, d in (("ask_after_1s", 1.0), ("ask_after_2s", 2.0)):
            if snap.get(k) is None and now >= t["bought_at"] + d:
                asks = self._asks_now(mt)
                if asks:
                    snap[k] = asks[t["side"]]

    def tick(self, now: Optional[float] = None):
        now = time.time() if now is None else now
        with self.lock:
            self._speed_check(now)
        super().tick(now)

    def get_state(self) -> Dict[str, Any]:
        st = super().get_state()
        st["rule"].update({"sure": True, "min_chance": self.MIN_CHANCE, "margin": self.MARGIN, "drop": self.DROP})
        st["sure_view"] = self.last_view
        hist = [h for h in self.history if (h.get("snapshot") or {}).get("ask_after_1s") is not None]
        if hist:
            st["sure_slip_1s"] = round(sum(h["snapshot"]["ask_after_1s"] - h["entry"] for h in hist) / len(hist), 4)
        return st
