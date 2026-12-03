"""Flip paper bot for Polymarket's 5-minute rounds (user's go-ahead 2026-12-02).

RULE (fixed before testing on new rounds)
  TRIGGER  the round that just ended was either
             - a BIG move: its size is over 2.5x the median size of the 12 rounds before it, or
             - the 4th (or later) round in a row that went the same way.
  ENTRY    5-15 s into the next round, buy $10 of the OTHER side (the flip) while its ask is 40-60c.
  EXIT     none: hold to Polymarket's result.
  COSTS    taker fee rate*p*(1-p) per share (BTC 0.05, ETH 0.01).
WHY  research/pm_next_round_test.py: on 60 days of Binance 1-minute candles (about 17,000 5-minute rounds per
     coin) the next round went the same way only 44-46% of the time after a big move or a 4+ streak, on BTC and on
     ETH and in both 30-day halves. On the recorded Polymarket books (Nov 27 - Dec 2) the flip side still cost about
     50c 5-15 s in, and won 57.6% (118 trades, +$1.55 a $10 trade) - promising but below the pass line (t = 1.6).
     Pass/fail decided in advance: after ~150 trades (BTC and ETH bots together), win rate at least 3 points above
     break-even, else drop it.
DATA  Round size = the oracle's 60 s TWAP at the round's end minus at its start: Chainlink, the series Polymarket
      settles on (the same TWAP is the next round's price to beat). The feed keeps only 5 minutes of Chainlink
      points, so the bot records each round boundary itself as it passes; after a restart it needs about an hour
      (13 boundaries, at least 8 earlier rounds) before the size test works. Direction and streaks use Polymarket's
      own result of each round (or its 90c+ price right after the close).
"""
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .late_fav import LateFavBot
from .trend_15m import fee


class FlipBot(LateFavBot):
    BIG = 2.5           # a round's size vs the median of the 12 rounds before it
    STREAK = 4          # the round that ended is the 4th (or later) in a row the same way
    LOOKBACK = 12
    MIN_PRIOR = 8

    def __init__(self, analyzer, activity_callback=None, *, coin: str = "BTC", tag: str = "FLIP",
                 log_cat: str = "5M_FLIP", stake: float = 10.0, bankroll: float = 200.0,
                 enabled: bool = True, auto_start: bool = True):
        super().__init__(analyzer, activity_callback, stake=stake, bankroll=bankroll, fav_min=0.40, fav_max=0.60,
                         window_start=295, window_end=285, enabled=enabled, auto_start=auto_start,
                         tag=tag, log_cat=log_cat, coin=coin)
        self.bounds: Dict[int, float] = {}           # round boundary (Unix s) -> oracle 60 s TWAP there
        self.plans: Dict[int, Dict[str, Any]] = {}   # round -> the decision taken for it

    # ---------------------------------------------------------------- data
    def _record_boundary(self, now: float):
        b = int(now) // self.ROUND_S * self.ROUND_S
        if b in self.bounds or not (b + 2 <= now <= b + 200):
            return
        feed = getattr(self.analyzer, "feed", None)
        if feed is None or not hasattr(feed, "get_oracle_twap_at"):
            return
        try:
            v = feed.get_oracle_twap_at(self.coin, b)
        except Exception:
            v = None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            self.bounds[b] = float(v)
            for old in sorted(self.bounds)[:-20]:
                del self.bounds[old]

    def _size(self, r: int) -> Optional[float]:
        a, b = self.bounds.get(r), self.bounds.get(r + self.ROUND_S)
        return None if a is None or b is None else abs(b - a)

    def size_ratio(self, prev: int) -> Optional[float]:
        """Size of round `prev` vs the median size of the 12 rounds before it; None without enough boundaries."""
        s = self._size(prev)
        prior = [x for x in (self._size(prev - k * self.ROUND_S) for k in range(1, self.LOOKBACK + 1)) if x is not None]
        if s is None or len(prior) < self.MIN_PRIOR:
            return None
        med = statistics.median(prior)
        return s / med if med > 0 else None

    def streak(self, prev: int, first: str) -> int:
        n = 1
        for k in range(1, self.STREAK):
            if self._winner(prev - k * self.ROUND_S) != first:
                break
            n += 1
        return n

    def plan(self, r: int) -> Dict[str, Any]:
        """Decide (once) whether round r is a flip round and which side to buy."""
        if r in self.plans:
            return self.plans[r]
        prev = r - self.ROUND_S
        last = self._winner(prev)
        if last not in ("UP", "DOWN"):
            return {"wait": True, "why": "the last round's result is not known yet"}
        ratio = self.size_ratio(prev)
        run = self.streak(prev, last)
        big = ratio is not None and ratio > self.BIG
        p = {"last": last, "ratio": None if ratio is None else round(ratio, 2), "streak": run,
             "side": ("DOWN" if last == "UP" else "UP") if (big or run >= self.STREAK) else None,
             "reason": " and ".join(x for x in (
                 f"a big move ({ratio:.1f}x the usual size)" if big else "",
                 f"{run}+ rounds in a row {last}" if run >= self.STREAK else "") if x)}
        if ratio is None:
            p["note"] = (f"size test not ready ({len(self.bounds)} round prices recorded; needs about an hour after "
                         "a restart)")
        self.plans[r] = p
        for old in sorted(self.plans)[:-30]:
            del self.plans[old]
        return p

    # ---------------------------------------------------------------- one tick
    def tick(self, now: Optional[float] = None):
        now = time.time() if now is None else now
        self._record_boundary(now)
        super().tick(now)

    def _maybe_enter(self, now: float):
        r = int(now) // self.ROUND_S * self.ROUND_S
        if r in self.decided_rounds or now < r + self.entry_seconds:
            return
        if now > r + self.latest_entry_seconds:
            self.decided_rounds.add(r)
            return
        p = self.plan(r)
        if p.get("wait"):
            return
        if p["side"] is None:
            self.decided_rounds.add(r)
            self._log(f"{self.TAG}: no flip this round",
                      f"Last round {p['last']}: size {('%.1fx the usual' % p['ratio']) if p['ratio'] is not None else 'not known'}, "
                      f"{p['streak']} in a row. Needs over {self.BIG:g}x or {self.STREAK}+ in a row."
                      + (f" ({p['note']})" if p.get("note") else ""))
            return
        m = self._market(r)
        if not m.get("found") or m.get("price_source") != "clob":
            return
        side = p["side"]
        try:
            px = round(float(m["price_up" if side == "UP" else "price_down"]), 3)
        except (KeyError, TypeError, ValueError):
            return
        if not self.min_price <= px <= self.max_price:
            if now >= r + self.latest_entry_seconds - 1:
                self.decided_rounds.add(r)
                self._log(f"{self.TAG}: flip round skipped (price)",
                          f"{side} cost {px * 100:.0f}c, outside {self.min_price * 100:.0f}-{self.max_price * 100:.0f}c.")
            return
        self.decided_rounds.add(r)
        for old in sorted(self.decided_rounds)[:-50]:
            self.decided_rounds.discard(old)
        shares = self.stake / px
        commission = fee(shares, px, self.FEE_RATE)
        if self.stake + commission > self.balance:
            self._log(f"{self.TAG}: not enough paper balance", f"Need ${self.stake + commission:.2f}, have ${self.balance:.2f}.",
                      "warning")
            return
        into = int(now - r)
        self.balance -= self.stake + commission
        self.fees_paid += commission
        self.active = {"round_ts": r, "side": side, "entry": px, "shares": shares, "cost": self.stake,
                       "commission": commission, "half_sold": False, "banked": 0.0,
                       "opened": datetime.now(timezone.utc).isoformat(), "notes": [], "market": None,
                       "snapshot": {"shares": shares, "cost": self.stake, "commission": commission,
                                    "last_round": p["last"], "size_ratio": p["ratio"], "streak": p["streak"]},
                       "why": f"The last round went {p['last']} after {p['reason']}; {into} s into this round the rule "
                              f"bought the other side, {side}, at {px * 100:.0f}c and holds to the result."}
        self._log(f"{self.TAG}: BUY {side} @ {px * 100:.0f}c (${self.stake:g}) - flip",
                  f"Last round {p['last']} after {p['reason']}. {shares:.2f} shares, fee ${commission:.3f}. Held to the result.",
                  "accent")
        self._record_volume(now, r)                       # also the volume of the round that just ended

    def get_state(self) -> Dict[str, Any]:
        st = super().get_state()
        st["rule"].update({"flip": True, "big": self.BIG, "streak": self.STREAK, "lookback": self.LOOKBACK})
        r = int(self.last_tick or time.time()) // self.ROUND_S * self.ROUND_S
        st["flip_ready"] = self.size_ratio(r - self.ROUND_S) is not None
        st["flip_bounds"] = len(self.bounds)
        st["flip_last_plan"] = self.plans.get(r)
        return st
