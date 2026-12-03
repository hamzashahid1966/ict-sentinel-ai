"""LATE-FAIR paper bot (user's go-ahead 2026-12-03): the late-favourite rule, but only when the favourite's price is
at or below our own chance for it.

RULE (fixed before testing on new rounds)
  WHEN     the first moment with 120-90 s left that a side's ask is 60-80c (the dearer one if both are).
  CHECK    our chance for that side (Chainlink-settlement model, crypto_5m/sure_bot.py). Buy only if
           ask <= our chance; if the market prices it above our chance, skip the round.
  STAKE    $17 a trade (sized for about $50 a day if the edge holds).
  DAY STOP no more trades for the rest of the UTC day once the day's settled P&L reaches +$50 or -$50.
  EXIT     none: hold to Polymarket's result.  COSTS taker fee 0.05*p*(1-p)/share (BTC).
WHY  research/pm_late_fair_filter_test.py on the recorded books (Nov 27 - Dec 2, 385 BTC late trades): when the
     ask was above our chance the late rule lost -$0.54 a $10 trade (won 67.5%); at or below it, +$0.89 (won 77.7%;
     +$0.60 bought 1 s late), positive in both halves - but t = 1.9 (not proven) and ETH did not show it. The stop
     limits a bad day; it does not create an edge.
Pass/fail decided in advance: after ~150 trades, win rate at least 3 points above break-even, else drop it.
It replaces LATE-F74, which broke its own -$50 day rule on Dec 2 and Dec 3.
"""
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .sure_bot import SureBot


class LateFairBot(SureBot):
    BAND = (0.60, 0.80)
    DAY_TARGET = 50.0
    DAY_LOSS = 50.0

    def __init__(self, analyzer, activity_callback=None, *, coin: str = "BTC", tag: str = "LATE-FAIR",
                 log_cat: str = "5M_LATE_FAIR", stake: float = 17.0, bankroll: float = 400.0,
                 enabled: bool = True, auto_start: bool = True):
        super().__init__(analyzer, activity_callback, coin=coin, tag=tag, log_cat=log_cat, stake=stake,
                         bankroll=bankroll, enabled=enabled, auto_start=auto_start)
        self.window_start, self.window_end = 120, 90
        self.entry_seconds, self.latest_entry_seconds = self.ROUND_S - 120, self.ROUND_S - 90
        self.min_price, self.max_price = self.BAND

    def day_pnl(self, now: float) -> float:
        day = int(now) // 86400 * 86400
        return sum(h.get("pnl") or 0.0 for h in self.history if h.get("round_ts", 0) >= day)

    def day_stopped(self, now: float) -> Optional[str]:
        p = self.day_pnl(now)
        if p >= self.DAY_TARGET:
            return f"day target reached (+${p:.2f} of +${self.DAY_TARGET:g})"
        if p <= -self.DAY_LOSS:
            return f"day loss limit reached (-${-p:.2f} of -${self.DAY_LOSS:g})"
        return None

    def _maybe_enter(self, now: float):
        r = int(now) // self.ROUND_S * self.ROUND_S
        tau = r + self.ROUND_S - now
        if r in self.decided_rounds or tau > self.window_start:
            return
        if tau < self.window_end:
            self.decided_rounds.add(r)
            return
        stop = self.day_stopped(now)
        if stop:
            self.decided_rounds.add(r)
            self._log(f"{self.TAG}: stopped for today", f"{stop}; trading again from 00:00 UTC.")
            return
        mt = self._round_meta(r)
        if not mt:
            return
        asks = self._asks_now(mt)
        if not asks:
            return
        ch = self.chance_up(now, float(mt["K"]), tau)
        if ch:
            self.last_view = {"round_ts": r, "tau": round(tau), "chance_up": round(ch["up"], 3),
                              "ask_up": asks["UP"], "ask_down": asks["DOWN"], "K": ch["K"], "S": round(ch["S"], 4)}
        pick = None
        for side in ("UP", "DOWN"):
            a = asks[side]
            if self.BAND[0] <= a <= self.BAND[1] and (pick is None or a > pick[1]):
                pick = (side, a)
        if pick is None:
            if tau <= self.window_end + 1:
                self.decided_rounds.add(r)
            return
        if not ch:
            return
        side, a = pick
        chance = ch["up"] if side == "UP" else 1 - ch["up"]
        if a > chance:
            self.decided_rounds.add(r)
            self._log(f"{self.TAG}: skip round (overpriced)",
                      f"{side} favourite at {a * 100:.0f}c but our chance is only {chance * 100:.0f}% "
                      f"(coin {ch['S']:,.2f} vs price to beat {ch['K']:,.2f}, {int(tau)} s left).")
            return
        self._buy(r, side, a, chance, ch, now)
        if self.active:
            self.active["why"] = (f"{int(tau)} s before the close {side} was the favourite at {a * 100:.0f}c and our "
                                  f"chance was {chance * 100:.0f}% (at or above the price), so the late rule bought it; "
                                  f"held to the result.")

    def get_state(self) -> Dict[str, Any]:
        st = super().get_state()
        now = self.last_tick or time.time()
        st["rule"].update({"sure": False, "late_fair": True, "day_target": self.DAY_TARGET,
                           "day_loss": self.DAY_LOSS})
        st["day_pnl"] = round(self.day_pnl(now), 2)
        st["day_stop"] = self.day_stopped(now)
        return st
