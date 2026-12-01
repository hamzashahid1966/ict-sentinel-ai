"""
PAPER bot for Polymarket's BTC 15-minute Up/Down rounds, running the same trend rule as the 5-minute bot.

It never places real orders. Every second it reads the current 15-minute round from Polymarket (through the
same analyzer the 5-minute bot uses, so the local install gets live WebSocket prices), and:
  ENTRY   `entry_seconds` into a round, take the side that won the previous 15-minute round and buy `stake`
          dollars at its best ask, only if that price is between `min_price` and `max_price`.
  EXITS   either in two parts (sell half at +`half_at`, the rest at +`rest_at`), or all at once at
          +`single_tp` when that is set; plus, if `late_exit_seconds` is set, sell what is left in the last
          `late_exit_seconds` when the bid is under `late_exit_price`. Otherwise hold to the result.
  LIMIT   with `limit_exits`, the profit targets are resting limit sell orders placed right after buying:
          they fill when the best bid reaches the order's price, at that price, with no fee (makers pay none).
          The last-minute exit still sells at the bid.
  COSTS   Polymarket's taker fee 0.05 * p * (1 - p) per share on every buy and sell; sales at the best bid.
The rule's numbers are passed in by the caller, so the local install and the online server can each run the
15-minute bot with the same rule as their own 5-minute bot.
"""

import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .day_plan import DayGuard, market_check, review_trade

ROUND = 900


def fee(shares: float, price: float, rate: float = 0.05) -> float:
    # Taker fee per Polymarket's fee table: 0.05 on BTC 5m/15m up/down, 0.01 on every other crypto market
    # (ETH/SOL/XRP rounds), checked against each round's feeSchedule on 2026-12-01.
    return shares * rate * price * (1 - price)


class Trend15mBot:
    FEE_RATE = 0.05                                   # BTC 15m taker fee rate
    ROUND_S = ROUND          # round length in seconds (a subclass can trade another timeframe)
    TF = "15m"
    TAG = "15M"              # prefix of activity titles
    LOG_CAT = "15M_TREND"

    def __init__(self, analyzer, activity_callback=None, *, stake: float = 20.0, bankroll: float = 400.0,
                 min_price: float = 0.50, max_price: float = 0.85, entry_seconds: int = 10, latest_entry_seconds: int = 60,
                 half_at: Optional[float] = 0.30, rest_at: Optional[float] = 0.45, single_tp: Optional[float] = None,
                 late_exit_seconds: Optional[int] = 60, late_exit_price: float = 0.30,
                 limit_exits: bool = False, day_target: Optional[float] = None, day_loss_limit: Optional[float] = None,
                 market_minutes: int = 60,
                 enabled: bool = True, auto_start: bool = True):
        self.analyzer = analyzer
        self.activity_callback = activity_callback
        self.stake, self.min_price, self.max_price = stake, min_price, max_price
        self.entry_seconds = entry_seconds
        # Latest entry (user's choice 2026-11-29): normal entries land ~11 s in. A bot switched on mid-round
        # would otherwise buy many minutes late at a worse price, so past this it sits the round out.
        self.latest_entry_seconds = latest_entry_seconds
        self.half_at, self.rest_at, self.single_tp = half_at, rest_at, single_tp
        self.late_exit_seconds, self.late_exit_price = late_exit_seconds, late_exit_price
        self.limit_exits = limit_exits
        # The user's day plan (day_plan.py) when day_target is set: stop for the day at +day_target, cool down
        # 3 rounds after 3 losses in a row (no cool-down after wins, 2026-11-29), then trade only when the BTC trend agrees.
        self.day_guard = DayGuard(self.ROUND_S, target=day_target if day_target else 0.0, enabled=bool(day_target),
                                  loss_limit=day_loss_limit, per_day=False)   # counts from the last reset (2026-11-30)
        self.market_minutes = market_minutes
        self._reviews: List[Dict[str, Any]] = []
        self._review_at: Dict[int, float] = {}
        self.starting_balance = bankroll
        self.balance = bankroll
        self.realized_pnl = 0.0
        self.fees_paid = 0.0
        self.is_enabled = enabled
        self.active: Optional[Dict[str, Any]] = None
        self.history: List[Dict[str, Any]] = []
        self.decided_rounds = set()
        self._winner_cache: Dict[int, str] = {}
        self.lock = threading.RLock()
        self.last_tick = 0.0
        self._thread = None
        if auto_start:
            self.start()

    def flatten_and_reset(self) -> Dict[str, Any]:
        """Dashboard button (user's request 2026-11-29): close any open paper trade and reset everything -
        balance, trade list, day plan, streaks and cool-down - without restarting."""
        with self.lock:
            dropped = 1 if self.active is not None else 0
            self.active = None
            self.balance = self.starting_balance
            self.realized_pnl = 0.0
            self.fees_paid = 0.0
            self.history = []
            self._reviews = []
            self._review_at = {}
            self.decided_rounds = {int(time.time()) // self.ROUND_S * self.ROUND_S}    # start with the next round
            old = self.day_guard
            self.day_guard = DayGuard(self.ROUND_S, target=old.target, streak=old.streak, watch_rounds=old.watch_rounds,
                                      enabled=old.enabled, loss_limit=old.loss_limit, win_cooldown=old.win_cooldown,
                                      per_day=old.per_day)
            self.day_guard.path = old.path
            if old.path:
                self.day_guard._save()
        self._log("15M: flattened and reset", f"Closed {dropped} open trade(s); balance ${self.balance:.2f}, "
                  "day plan back to $0. Trading again from the next round.")
        return {"ok": True, "balance": self.balance, "closed": dropped}

    def start(self):
        """Start the once-a-second loop (the web server does this; tests and scripts never do)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="trend-15m", daemon=True)
            self._thread.start()
        return self

    # ---------------------------------------------------------------- helpers
    def _log(self, title: str, details: str = "", level: str = "info"):
        if title.startswith("15M") and self.TAG != "15M":
            title = self.TAG + title[3:]
        if self.activity_callback:
            try:
                self.activity_callback(self.LOG_CAT, title, details, level)
            except Exception:
                pass

    def _market(self, round_ts: int) -> Dict[str, Any]:
        try:
            return self.analyzer.fetch_polymarket_market("BTC", round_ts, timeframe=self.TF) or {}
        except Exception:
            return {}

    def _winner(self, round_ts: int) -> Optional[str]:
        if round_ts in self._winner_cache:
            return self._winner_cache[round_ts]
        m = self._market(round_ts)
        if not m.get("found"):
            return None
        w = m.get("winning_outcome")
        if not w:
            up = m.get("price_up")
            if up is None or 0.1 < float(up) < 0.9:
                return None
            w = "UP" if float(up) >= 0.5 else "DOWN"
        self._winner_cache[round_ts] = w
        if len(self._winner_cache) > 30:
            self._winner_cache.pop(min(self._winner_cache))
        return w

    def toggle(self) -> bool:
        with self.lock:
            self.is_enabled = not self.is_enabled
        self._log("15M bot " + ("started" if self.is_enabled else "paused"))
        return self.is_enabled

    # ---------------------------------------------------------------- one tick
    def _loop(self):
        while True:
            try:
                self.tick()
            except Exception:
                pass
            time.sleep(1.0)

    def tick(self, now: Optional[float] = None):
        now = time.time() if now is None else now
        self.last_tick = now
        with self.lock:
            if self.active is not None:
                self._manage(now)
            if self.active is None and self.is_enabled:
                self._maybe_enter(now)
        self._run_reviews(now)

    def _maybe_enter(self, now: float):
        r = int(now) // self.ROUND_S * self.ROUND_S
        if r in self.decided_rounds or now < r + self.entry_seconds:
            return
        if self.day_guard.blocked(now, r):
            self.decided_rounds.add(r)                       # sit this round out (logged when it started)
            return
        if now > r + self.latest_entry_seconds:              # joined late (switched on mid-round)
            self.decided_rounds.add(r)
            self._log("15M: skip round (joined late)",
                      f"{int(now - r)} s into the round; the rule only buys in the first {self.latest_entry_seconds} s. "
                      "Waiting for the next round.")
            return
        prev = self._winner(r - self.ROUND_S)
        if prev is None:
            return                                           # not known yet: try again next second
        m = self._market(r)
        if not m.get("found") or m.get("price_source") != "clob":
            return
        px = round(float(m["price_up"] if prev == "UP" else m["price_down"]), 3)
        self.decided_rounds.add(r)
        if len(self.decided_rounds) > 50:
            self.decided_rounds.discard(min(self.decided_rounds))
        if not self.min_price <= px <= self.max_price:
            self._log(f"15M: skip round ({prev} costs {px * 100:.0f}c)",
                      f"Previous 15-minute round won by {prev}; outside {self.min_price * 100:.0f}-{self.max_price * 100:.0f}c.")
            return
        mc = market_check(prev, self.market_minutes, now=now)
        resuming = self.day_guard.enabled and self.day_guard.need_agree
        if resuming and not mc.get("agrees"):
            self._log(f"15M day plan: skip round, the market does not agree with {prev} yet",
                      f"Cool-down is over; the bot waits for the BTC trend to point the same way. {mc['text']}")
            return
        shares = self.stake / px
        commission = fee(shares, px, self.FEE_RATE)
        if self.stake + commission > self.balance:
            self._log("15M: not enough paper balance", f"Need ${self.stake + commission:.2f}, have ${self.balance:.2f}.", "warning")
            return
        self.balance -= self.stake + commission
        self.fees_paid += commission
        self.active = {"round_ts": r, "side": prev, "entry": px, "shares": shares, "cost": self.stake,
                       "commission": commission, "half_sold": False, "banked": 0.0,
                       "opened": datetime.now(timezone.utc).isoformat(), "notes": [], "market": mc,
                       "snapshot": {"shares": shares, "cost": self.stake, "commission": commission},
                       "why": f"Previous 15-minute round won by {prev}; the rule buys {prev} at {px * 100:.0f}c "
                              f"(it buys only at {self.min_price * 100:.0f}-{self.max_price * 100:.0f}c)."}
        if resuming:
            self.day_guard.resumed()
            self._log("15M day plan: back to trading", f"The market agrees with {prev}. {mc['text']}")
        self._log(f"15M: BUY {prev} @ {px * 100:.0f}c (${self.stake:g})",
                  f"Previous 15-minute round won by {prev}; {shares:.2f} shares, fee ${commission:.3f}.", "accent")

    def _limit_price(self, pct: float) -> Optional[float]:
        """Price (whole cents, rounded up) at which a no-fee sale of the shares held makes +pct on the stake
        still held; None above 99c (such an order cannot be placed)."""
        t = self.active
        if t["shares"] <= 0:
            return None
        cents = math.ceil((t["cost"] + t["commission"] + pct * t["cost"]) / t["shares"] * 100 - 1e-9)
        return cents / 100 if cents <= 99 else None

    def limit_prices(self) -> Dict[str, Optional[float]]:
        """The resting sell orders' prices for the open trade (for the dashboard)."""
        if not self.active or not self.limit_exits:
            return {}
        if self.single_tp is not None:
            return {"all": self._limit_price(self.single_tp)}
        out = {"rest": self._limit_price(self.rest_at)} if self.rest_at is not None else {}
        if not self.active["half_sold"] and self.half_at is not None:
            out["half"] = self._limit_price(self.half_at)
        return out

    def _sell(self, shares: float, bid: float, note: str, maker: bool = False) -> float:
        """Sell part of the open trade at the bid (or a filled limit order at its price, no fee); returns that
        part's profit (already booked)."""
        t = self.active
        frac = shares / t["shares"]
        part_cost, part_comm = t["cost"] * frac, t["commission"] * frac
        exit_fee = 0.0 if maker else fee(shares, bid, self.FEE_RATE)
        self.fees_paid += exit_fee
        proceeds = shares * bid - exit_fee
        pnl = proceeds - part_cost - part_comm
        t["shares"] -= shares
        t["cost"] -= part_cost
        t["commission"] -= part_comm
        t["banked"] += pnl
        self.balance += proceeds
        self.realized_pnl += pnl
        t["notes"].append(f"{note} at {bid * 100:.0f}c ({pnl:+.2f}$)")
        t["sold_early"] = True
        return pnl

    def _close(self, result: str, settle_price: float):
        t = self.active
        h = {"round_ts": t["round_ts"], "side": t["side"], "entry": t["entry"],
             "stake": self.stake, "pnl": round(t["banked"], 2),
             "status": "WON" if t["banked"] >= 0 else "LOST", "result": result,
             "notes": t["notes"], "opened": t["opened"], "settle_price": settle_price,
             "market": t.get("market"), "why": t.get("why"), "snapshot": t.get("snapshot"),
             "sold_early": bool(t.get("sold_early")), "review": None}
        self.history.insert(0, h)
        del self.history[200:]
        self._reviews.append(h)
        del self._reviews[:-30]
        msg = self.day_guard.record(h["pnl"], time.time(), t["round_ts"])
        if msg:
            self._log("15M day plan: " + msg.split(":")[0], msg, "accent")
        self._log(f"15M: closed {t['side']} ({t['banked']:+.2f}$)", "; ".join(t["notes"]) or result,
                  "success" if t["banked"] >= 0 else "warning")
        self.active = None

    def _manage(self, now: float):
        t = self.active
        r_end = t["round_ts"] + self.ROUND_S
        if now >= r_end:                                      # round over: settle what is left at the result
            w = self._winner(t["round_ts"])
            if w is None:
                return
            if t["shares"] > 1e-9:
                payout = t["shares"] * (1.0 if w == t["side"] else 0.0)
                pnl = payout - t["cost"] - t["commission"]
                t["banked"] += pnl
                self.balance += payout
                self.realized_pnl += pnl
                t["notes"].append(f"held to the result: {w} won ({pnl:+.2f}$)")
            self._close(f"{w} won", 1.0 if w == t["side"] else 0.0)
            return
        m = self._market(t["round_ts"])
        if not m.get("found") or m.get("price_source") != "clob":
            return
        bid = float(m["bid_up"] if t["side"] == "UP" else m["bid_down"])
        t["last_bid"] = bid
        if bid <= 0:
            return
        if self.limit_exits:
            if self._limit_fills(bid):
                return
        else:
            if self._market_exits(bid):
                return
        if self.late_exit_seconds is not None and r_end - now <= self.late_exit_seconds and bid < self.late_exit_price:
            self._sell(t["shares"], bid, f"sold in the last {self.late_exit_seconds // 60 or 1} min "
                                         f"(under {self.late_exit_price * 100:.0f}c)")
            self._close("late exit", bid)

    def _limit_fills(self, bid: float) -> bool:
        """Resting sell orders: fill each one whose price the best bid has reached. True if the trade closed."""
        t = self.active
        if self.single_tp is not None:
            p = self._limit_price(self.single_tp)
            if p is not None and bid >= p:
                self._sell(t["shares"], p, f"limit sell filled (+{self.single_tp * 100:.0f}%, no fee)", maker=True)
                self._close("limit sell", p)
                return True
            return False
        if not t["half_sold"] and self.half_at is not None:
            p = self._limit_price(self.half_at)
            if p is not None and bid >= p:
                self._sell(t["shares"] / 2, p, f"limit sell filled: half (+{self.half_at * 100:.0f}%, no fee)", maker=True)
                t["half_sold"] = True
                self._log(f"15M: limit sell filled, half at {p * 100:.0f}c", "The other half's order keeps waiting.", "success")
        if t["half_sold"] and self.rest_at is not None:
            p = self._limit_price(self.rest_at)
            if p is not None and bid >= p:
                self._sell(t["shares"], p, f"limit sell filled: the rest (+{self.rest_at * 100:.0f}%, no fee)", maker=True)
                self._close("limit sell", p)
                return True
        return False

    def _market_exits(self, bid: float) -> bool:
        """Sell at the bid (taker) once a target is reached. True if this tick is done."""
        t = self.active
        held_cost = t["cost"] + t["commission"]
        gain = (t["shares"] * bid - fee(t["shares"], bid, self.FEE_RATE) - held_cost) / t["cost"] if t["cost"] > 0 else 0.0
        if self.single_tp is not None:
            if gain >= self.single_tp:
                self._sell(t["shares"], bid, f"cashed out (+{self.single_tp * 100:.0f}%)")
                self._close("cashed out", bid)
                return True
        else:
            if not t["half_sold"] and self.half_at is not None and gain >= self.half_at:
                self._sell(t["shares"] / 2, bid, f"sold half (+{self.half_at * 100:.0f}%)")
                t["half_sold"] = True
                self._log(f"15M: sold half at {bid * 100:.0f}c", "The other half waits for the next target.", "success")
                return True
            if t["half_sold"] and self.rest_at is not None and gain >= self.rest_at:
                self._sell(t["shares"], bid, f"sold the rest (+{self.rest_at * 100:.0f}%)")
                self._close("cashed out", bid)
                return True
        return False

    def _run_reviews(self, now: float):
        """Review each closed trade once its round is over: where it closed, candles, sell early or not."""
        for h in list(self._reviews):
            end = h["round_ts"] + self.ROUND_S
            if now < end + 15 or now < self._review_at.get(id(h), 0):
                continue
            self._review_at[id(h)] = now + 20
            w = self._winner(h["round_ts"])
            if w is None and now < end + 900:
                continue
            try:
                h["review"] = review_trade(h["side"], h["round_ts"], self.ROUND_S, w, h["pnl"], h.get("snapshot") or {},
                                           h.get("sold_early", False), h.get("market"))
            except Exception:
                continue
            self._reviews.remove(h)
            self._review_at.pop(id(h), None)

    # ---------------------------------------------------------------- dashboard
    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            won = sum(1 for h in self.history if h["status"] == "WON")
            # Polymarket settles on Chainlink BTC/USD, so show that price (as its page does); Binance BTCUSDT
            # is in Tether and sits ~$50-100 higher, which made "current vs price to beat" look wrong.
            spot, spot_source = None, None
            try:
                o = self.analyzer.feed.get_oracle_analysis("BTC")
                spot, spot_source = float(o["spot"]), o.get("source")
            except Exception:
                try:
                    spot, spot_source = float(self.analyzer.feed.get_price("BTC")), "binance"
                except Exception:
                    pass
            return {"spot": spot, "spot_source": spot_source, "fees_paid": round(self.fees_paid, 3),"is_enabled": self.is_enabled, "trading_mode": "PAPER", "timeframe": self.TF,
                    "stake": self.stake, "balance": round(self.balance, 2), "starting_balance": self.starting_balance,
                    "realized_pnl": round(self.realized_pnl, 2), "total_trades": len(self.history),
                    "day_plan": self.day_guard.state(),
                    "total_won": won, "total_lost": len(self.history) - won,
                    "rule": {"min_price": self.min_price, "max_price": self.max_price, "entry_seconds": self.entry_seconds, "latest_entry_seconds": self.latest_entry_seconds,
                             "half_at": self.half_at, "rest_at": self.rest_at, "single_tp": self.single_tp,
                             "late_exit_seconds": self.late_exit_seconds, "late_exit_price": self.late_exit_price,
                             "limit_exits": self.limit_exits},
                    "active_trade": dict(self.active, limit_prices=self.limit_prices()) if self.active else None,
                    "history": self.history[:30], "last_tick": self.last_tick}

