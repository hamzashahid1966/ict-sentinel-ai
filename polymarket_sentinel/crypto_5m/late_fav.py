"""Late-favourite paper bot for Polymarket's BTC 5-minute rounds (experiment, user's go-ahead 2026-11-30).

RULE (fixed before testing on new data, so the result is honest)
  ENTRY  between 120 s and 90 s before the round closes, buy $10 of the side the market already favours,
         only while its price is 60-80c (if neither side is in that band, skip the round).
  EXIT   none: hold to the result (Polymarket's result; same settlement as the 15M bot).
  COSTS  taker fee 0.05 * p * (1 - p) per share.
WHY      On 3 recorded days (Nov 28-30, research/pm5m_fair_value_test.py) favourites at 60-80c with 90-120 s
         left won 77-81% while their price said ~71% (+$0.75 to +$1.36 per $10 trade, every day green). Nearby
         settings did not, so it may be luck: this paper bot tests it on rounds it has never seen.
         No day plan, so it trades every qualifying round and collects data quickly.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .trend_15m import Trend15mBot, fee


class LateFavBot(Trend15mBot):
    ROUND_S = 300
    TF = "5m"
    TAG = "LATE"
    LOG_CAT = "5M_LATE"

    def __init__(self, analyzer, activity_callback=None, *, stake: float = 10.0, bankroll: float = 200.0,
                 fav_min: float = 0.60, fav_max: float = 0.80, window_start: int = 120, window_end: int = 90,
                 enabled: bool = True, auto_start: bool = True):
        super().__init__(analyzer, activity_callback, stake=stake, bankroll=bankroll, min_price=fav_min,
                         max_price=fav_max, entry_seconds=self.ROUND_S - window_start,
                         latest_entry_seconds=self.ROUND_S - window_end, half_at=None, rest_at=None,
                         single_tp=None, late_exit_seconds=None, limit_exits=False, day_target=None,
                         enabled=enabled, auto_start=auto_start)
        self.window_start, self.window_end = window_start, window_end

    def _maybe_enter(self, now: float):
        r = int(now) // self.ROUND_S * self.ROUND_S
        if r in self.decided_rounds or now < r + self.entry_seconds:
            return
        if now > r + self.latest_entry_seconds:              # window over (or joined late): skip this round
            self.decided_rounds.add(r)
            return
        m = self._market(r)
        if not m.get("found") or m.get("price_source") != "clob":
            return
        side, px = None, None
        for s_, key in (("UP", "price_up"), ("DOWN", "price_down")):
            try:
                p = round(float(m[key]), 3)
            except (KeyError, TypeError, ValueError):
                continue
            if self.min_price <= p <= self.max_price:
                side, px = s_, p
        if side is None:
            if now >= r + self.latest_entry_seconds - 1:      # last second of the window: log the skip once
                self.decided_rounds.add(r)
                self._log("LATE: skip round (no favourite at 60-80c)",
                          f"UP {float(m.get('price_up') or 0) * 100:.0f}c / DOWN {float(m.get('price_down') or 0) * 100:.0f}c "
                          f"between {self.window_start} and {self.window_end} s before the close.")
            return                                           # keep looking until the window ends
        self.decided_rounds.add(r)
        if len(self.decided_rounds) > 50:
            self.decided_rounds.discard(min(self.decided_rounds))
        shares = self.stake / px
        commission = fee(shares, px)
        if self.stake + commission > self.balance:
            self._log("LATE: not enough paper balance", f"Need ${self.stake + commission:.2f}, have ${self.balance:.2f}.",
                      "warning")
            return
        left = int(r + self.ROUND_S - now)
        self.balance -= self.stake + commission
        self.fees_paid += commission
        self.active = {"round_ts": r, "side": side, "entry": px, "shares": shares, "cost": self.stake,
                       "commission": commission, "half_sold": False, "banked": 0.0,
                       "opened": datetime.now(timezone.utc).isoformat(), "notes": [], "market": None,
                       "snapshot": {"shares": shares, "cost": self.stake, "commission": commission},
                       "why": f"{left} s before the close the market favoured {side} at {px * 100:.0f}c "
                              f"(the rule buys the favourite at {self.min_price * 100:.0f}-{self.max_price * 100:.0f}c "
                              f"with {self.window_start}-{self.window_end} s left) and holds to the result."}
        self._log(f"LATE: BUY {side} @ {px * 100:.0f}c (${self.stake:g})",
                  f"{left} s left; {shares:.2f} shares, fee ${commission:.3f}. Held to the result.", "accent")

    def get_state(self) -> Dict[str, Any]:
        st = super().get_state()
        st["rule"] = {"fav_min": self.min_price, "fav_max": self.max_price, "window_start": self.window_start,
                      "window_end": self.window_end, "hold_to_close": True}
        st["history"] = st["history"][:15]
        return st
