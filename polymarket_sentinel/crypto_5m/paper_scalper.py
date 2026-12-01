"""
Multi-Crypto Paper Execution Engine (BTC, ETH, SOL, XRP).
Manages $10 max sizing, round execution on best-edge coin at 2-minute mark, and per-coin win/loss ledger.
"""

import math
import os
import time
import threading
from typing import Dict, Any, List, Optional, Set
from datetime import datetime, timezone

from .models import Btc5mRound, Btc5mTrade
from .day_plan import DayGuard, market_check, review_trade
from .round_analyzer import MultiCryptoRoundAnalyzer


class MultiCryptoPaperScalper:
    def __init__(self, analyzer: MultiCryptoRoundAnalyzer, initial_bankroll: float = 50.0, activity_callback=None, auto_start: bool = True):
        self.analyzer = analyzer
        self.activity_callback = activity_callback
        self.lock = threading.RLock()
        self.initial_bankroll: float = initial_bankroll
        self.balance: float = initial_bankroll
        self.peak_balance: float = initial_bankroll
        self.realized_pnl: float = 0.0
        self.total_commissions_paid: float = 0.0
        self.active_trades: Dict[str, Btc5mTrade] = {}  # Strictly single active trade
        self.max_concurrent_trades: int = 1  # Hard cap: Exactly 1 trade at a time across all coins
        self.rejected_rounds: Set[str] = set()  # De-duplicate aborted orders for round
        self.trade_history: List[Btc5mTrade] = []
        self.is_enabled: bool = False  # Starts PAUSED by default until user clicks Start button
        # Paper exits: "HOLD" keeps every paper trade to the 5-minute result (default). "SCALP" uses the old
        # quick take-profit / 50c stop rules. On 251 recorded live rounds (research/pm_exit_rules.py) the
        # SCALP exits turned the same entries from +$31 (held) into -$40: small wins, big stop-outs.
        self.paper_exit_mode: str = os.environ.get("POLY_PAPER_EXIT", "HOLD").strip().upper()
        # Paper entry strategy. "TREND1" (default, the user's rule, 2026-11-26): BTC only, $1 per round, buy
        # the side that won the previous 5-minute round if it costs 50-85c, at least 10 s into the round;
        # cash out once the bid is worth +40% on the stake, otherwise hold to the result. Backtest before
        # building (research/pm_user_rule.py): -6c to -10c per $1 over ~9,500 rounds, so watch it on paper.
        # "EDGE" = the original model signals with $5 bets. In LIVE (real-money) mode TREND1 spends `trend_live_stake`
        # (dollars) with a fill-or-kill market order (like Polymarket's buy-by-dollars button), never above the cap.
        self.paper_strategy: str = os.environ.get("POLY_PAPER_STRATEGY", "TREND1").strip().upper()
        self.trend_stake: float = 10.0                      # paper stake per trade (user's choice 2026-11-26, was $1)
        self.trend_live_stake: float = 2.0                  # real-money stake (user's choice 2026-11-29: $5, then $2)
        self.trend_max_price: float = 0.85                  # user's choice 2026-11-26 (was 0.65)
        # Skip sides the current round is already moving against. 2026-11-26: raised from 35c to 50c (user's
        # choice). Backtests: 50-85c beat 35-85c on recorded real prices (+2.2c vs -0.2c per $1, 143 trades)
        # and over 41 days of minute prices (-6.2c vs -7.7c); research/pm_min50_test.py.
        self.trend_min_price: float = 0.50
        self.trend_take_profit: float = 0.40
        self.trend_min_seconds: int = 10                    # decide early, while prices are nearer 50c
        # Latest entry (user's choice 2026-11-29). Normal entries land 11-15 s in; a bot switched on mid-round
        # bought at 85 s and 151 s, paying more for less. Past this it sits the round out.
        self.trend_max_seconds: int = 45
        # Paper only (2026-11-26 trial): in the last 60 s, sell a trend trade whose bid is under 30c instead of
        # riding it to zero. On 217 recorded rounds this trimmed losses slightly (-1.9c -> -0.4c per $1),
        # within normal luck, so it is being watched on paper.
        self.trend_late_exit_seconds: int = 60
        # Paper exits in parts (user's choice 2026-11-26): sell half the shares once the trade is +30% on the
        # stake, then the rest at +45%. Replaces the single +40% cash-out on paper; live keeps +40%.
        self.trend_half_at: float = 0.30
        self.trend_rest_at: float = 0.45
        self.trend_late_exit_price: float = 0.30
        # Paper exits as resting LIMIT sell orders (user's choice 2026-11-27): right after buying, a sell order
        # for half the shares waits at the price that makes +30% and one for the rest at +45%. They fill when
        # a buyer's bid reaches that price, at that price, with no fee (makers pay none). The last-minute rule
        # still sells at the bid (taker). On 66 recorded live trades this lost $38 instead of $48
        # (research/pm_limit_exit_test.py): it saves the sell fee, it does not make the rule profitable.
        self.trend_limit_exits: bool = True
        # Hold-to-close (user's request 2026-11-28 for paper; 2026-11-29 for live too): no early sells at all,
        # no limit sells, no last-minute exit, no resting +40% sell order; every trend trade settles at the result.
        self.trend_hold_to_close: bool = True
        # LIVE (real money, 2026-11-27, user's request): right after the buy fills, rest a real sell order on
        # Polymarket at the +40% price, so it sells by itself, even if this computer is asleep. Polymarket's
        # smallest resting order is 5 shares, so a live trade buys at least `trend_live_min_shares` (~$2.65 to
        # $4.50 at 50-85c; the user has ~$10 in the account). The bot still settles the rest at the result.
        self.trend_live_sell_orders: bool = True
        self.trend_live_min_shares: float = 5.3              # a little over 5 so the buy fee cannot leave < 5
        self._order_check_at: Dict[str, float] = {}
        # The user's day plan (2026-11-28, polymarket_sentinel/crypto_5m/day_plan.py): stop for the day at +$25
        # (00:00-24:00 UTC) or at -$30, cool down 3 rounds after 3 losses in a row (not after wins, 2026-11-29) and then trade only
        # when the BTC trend agrees; every trade records the market check and, after its round, a review.
        self.day_guard = DayGuard(300, target=25.0, streak=3, watch_rounds=3, loss_limit=30.0,
                                  per_day=False)          # counts from the last reset (user, 2026-11-30)
        self.market_minutes: int = 15
        self._reviews: List[Btc5mTrade] = []
        self._review_at: Dict[int, float] = {}
        self._sell_retry_at: Dict[str, float] = {}          # live cash-out that failed: wait before retrying
        self._prev_winner_cache: Dict[int, str] = {}
        # Settlement (fix 2026-11-28): Polymarket publishes a 5m round's official result 1.5-7 minutes after
        # the close, but the next trade goes in ~10 s into the next round. So a round is settled at its end
        # from the order book (decided seconds after the close), or, if the book is still undecided after
        # `settle_wait_seconds`, from the bot's own start price. Both are checked against the official result
        # when it appears and the trade is corrected if they differ (one trade on 2026-11-28 was booked as a
        # loss with a start price $63 off the official one).
        self.settle_wait_seconds: int = 60
        self._unverified: List[Btc5mTrade] = []
        self._verify_at: Dict[int, float] = {}
        self.waiting_for_next_round: bool = False
        self.target_round_ts: int = 0
        self.stagger_interval_seconds: float = 15.0  # Condition timer: at least 15s gap between entering 2 coins
        self.last_entry_time: float = 0.0
        self.last_tick_time: float = time.time()
        self.last_analysis: Optional[Dict[str, Any]] = None
        self.live_executor = None
        self.trading_mode: str = "PAPER"  # "PAPER" or "LIVE"
        self.btc_only: bool = True  # Strict BTC-only mode by default

        # Start continuous 1-second background microstructure processing loop
        self._bg_thread = None
        self._watchdog_thread = None
        if auto_start:
            self._bg_thread = threading.Thread(target=self._background_ticker, daemon=True)
            self._bg_thread.start()
            self._watchdog_thread = threading.Thread(target=self._watchdog_ticker, daemon=True)
            self._watchdog_thread.start()

    @staticmethod
    def calculate_polymarket_fee(shares: float, price: float, fee_rate: float = 0.05) -> float:
        # 0.05 = Polymarket's real taker rate on BTC 5m/15m markets (fee schedule; was 0.07 here until 2026-11-29,
        # checked against the first live trades: $5 at 58c cost $0.10 in fees, not $0.15)
        """
        Official Polymarket dynamic parabolic taker fee formula:
        fee = shares * fee_rate * price * (1.0 - price)
        Matches Polymarket CLOB fees exactly.
        """
        p = max(0.01, min(0.99, price))
        raw_fee = shares * fee_rate * p * (1.0 - p)
        return round(max(0.001, raw_fee), 3)

    @property
    def active_trade(self) -> Optional[Btc5mTrade]:
        """Backwards compatibility accessor for first open trade."""
        if not self.active_trades:
            return None
        return list(self.active_trades.values())[0]

    @active_trade.setter
    def active_trade(self, trade: Optional[Btc5mTrade]):
        if trade is None:
            self.active_trades.clear()
        else:
            self.active_trades[trade.symbol] = trade

    def set_live_executor(self, live_executor):
        """Attaches live Polymarket CLOB execution engine."""
        self.live_executor = live_executor

    def set_trading_mode(self, mode: str):
        """Switches between PAPER simulation and LIVE real-money trading."""
        with self.lock:
            self.trading_mode = mode.upper()
            if self.trading_mode == "LIVE" and self.live_executor:
                acc = self.live_executor.get_account_status()
                if acc.get("connected") and acc.get("usdc_balance") is not None:
                    self.balance = round(float(acc.get("usdc_balance")), 2)
            elif self.trading_mode == "PAPER":
                if self.balance < 5.0:
                    self.balance = 50.0  # Reset simulated bankroll if depleted

    def _background_ticker(self):
        """Continuously processes prices, TWAP rolling index, trade triggers, and settlements every 1s."""
        while True:
            try:
                self.process_tick()
            except Exception:
                pass
            time.sleep(1.0)

    def _watchdog_ticker(self):
        """Monitors ticker health; auto-settles expired trades and recovers hung network workers."""
        while True:
            time.sleep(4.0)
            try:
                now = time.time()
                # 1. Autonomous epoch expiration check: never leave trades stuck past round close
                if self.active_trades:
                    with self.lock:
                        now_ts = int(now)
                        for sym, t in list(self.active_trades.items()):
                            try:
                                r_ts = int(t.round_id.split("-")[-1])
                                if now_ts >= r_ts + 300:
                                    cur_coins = self.last_analysis.get("coins", {}) if self.last_analysis else {}
                                    self._check_settlement(cur_coins)
                                    break
                            except Exception:
                                pass

                # 2. Watchdog thread revival if background worker stalled > 8s
                if self.is_enabled and (now - self.last_tick_time > 8.0):
                    if not self._bg_thread or not self._bg_thread.is_alive():
                        self._bg_thread = threading.Thread(target=self._background_ticker, daemon=True)
                        self._bg_thread.start()
            except Exception:
                pass

    def enable(self):
        """Activates the scalper with mid-round protection."""
        cb_payload = None
        with self.lock:
            self.is_enabled = True
            now_ts = int(time.time())
            cur_round = (now_ts // 300) * 300
            seconds_left = max(0, (cur_round + 300) - now_ts)
            # If started with less than 50s remaining, wait for next round to avoid last-minute spread volatility
            if seconds_left < 50:
                self.waiting_for_next_round = True
                self.target_round_ts = cur_round + 300
                cb_payload = (
                    "5M_SCALP",
                    "Scalper Armed (Next Round Prep)",
                    f"Only {seconds_left}s remaining in active candle. Arming for next clean session at {time.strftime('%H:%M', time.gmtime(self.target_round_ts))} UTC.",
                    "accent"
                )
            else:
                self.waiting_for_next_round = False
                self.target_round_ts = 0
                cb_payload = (
                    "5M_SCALP",
                    "Scalper Active & Armed",
                    f"Real-time edge surveillance active with {seconds_left}s remaining in candle.",
                    "success"
                )

        if cb_payload and self.activity_callback:
            try:
                self.activity_callback(*cb_payload)
            except Exception:
                pass

    def disable(self):
        """Pauses the scalper immediately."""
        with self.lock:
            self.is_enabled = False
            self.waiting_for_next_round = False
            self.target_round_ts = 0

    def toggle_active(self) -> bool:
        """Toggles the 5m automated scalper on/off based on user button click."""
        if self.is_enabled:
            self.disable()
        else:
            self.enable()
        return self.is_enabled

    def reset(self, bankroll: float = 50.0):
        """Wipes trade history, open slips, and resets paper bankroll back to initial $50.00 state (PAUSED)."""
        with self.lock:
            self.balance = bankroll
            self.peak_balance = bankroll
            self.realized_pnl = 0.0
            self.total_commissions_paid = 0.0
            self.active_trades.clear()
            self.rejected_rounds.clear()
            self.trade_history = []
            old_guard = self.day_guard
            self.day_guard = DayGuard(300, target=self.day_guard.target, streak=self.day_guard.streak,
                                      watch_rounds=self.day_guard.watch_rounds, enabled=self.day_guard.enabled,
                                      loss_limit=self.day_guard.loss_limit, win_cooldown=self.day_guard.win_cooldown,
                                      per_day=self.day_guard.per_day)
            self.day_guard.path = old_guard.path                # a reset starts the day plan fresh too
            self.day_guard._save()
            self._reviews = []
            self._unverified = []
            self.is_enabled = False
            self.waiting_for_next_round = False
            self.target_round_ts = 0
            self.last_entry_time = 0.0

    def flatten_and_reset(self) -> Dict[str, Any]:
        """Dashboard button (user's request 2026-11-29): close any open paper trade and reset everything -
        balance, trade list, day plan, streaks and cool-down - without restarting. Paper only."""
        if self.trading_mode == "LIVE":
            return {"ok": False, "reason": "Live mode is on: switch to paper first (use Cash out for a live trade)."}
        with self.lock:
            was_on = self.is_enabled
            dropped = len(self.active_trades)
            self.reset(self.initial_bankroll)
            self.is_enabled = was_on                             # keep running if it was running
            cur = int(time.time()) // 300 * 300
            self.rejected_rounds.add(f"{cur}_TREND1")           # start with the next round
        if self.activity_callback:
            self.activity_callback("5M_SCALP", "5M: flattened and reset",
                                   f"Closed {dropped} open trade(s); balance ${self.balance:.2f}, day plan back to $0. "
                                   "Trading again from the next round.", "info")
        return {"ok": True, "balance": self.balance, "closed": dropped}

    def process_tick(self) -> Dict[str, Any]:
        """
        Executed periodically.
        1. Analyzes all 4 coins (BTC, ETH, SOL, XRP).
        2. Settles previous round trade if expired.
        3. Executes new paper trade on up to 2 parallel coins with staggered condition timer ($10 each).
        """
        self.last_tick_time = time.time()
        analysis = self.analyzer.analyze_all_coins()
        self._verify_results()
        self._run_reviews()

        with self.lock:
            self.last_analysis = analysis

            # 1. Automated Settlement Check (runs even when paused)
            self._check_settlement(analysis["coins"])

            # 2. Automated Dynamic Exits (Auto Take-Profit @ 92¢ & Auto Stop-Loss Bailout @ 28¢)
            self._check_dynamic_exits(analysis["coins"])

            # 3. Check if mid-round waiting period has completed
            now_ts = int(time.time())
            cur_round_ts = (now_ts // 300) * 300
            if getattr(self, "_last_round_ts", 0) != cur_round_ts:
                self._last_round_ts = cur_round_ts
                self.rejected_rounds.clear()

            if self.waiting_for_next_round:
                if now_ts >= self.target_round_ts:
                    self.waiting_for_next_round = False
                    self.target_round_ts = 0
                    if self.activity_callback:
                        self.activity_callback(
                            category="5M_SCALP",
                            title="5M Session Open: Armed & Active",
                            details="Fresh 5-minute round started. Real-time edge surveillance active.",
                            level="info"
                        )

            # 4. Automated Trade Entry Check (Strict Single-Trade Execution across all 4 coins)
            now_time = time.time()
            time_since_last_entry = now_time - self.last_entry_time
            can_stagger_enter = (len(self.active_trades) == 0) or (time_since_last_entry >= self.stagger_interval_seconds)

            if (self.is_enabled and self.paper_strategy == "TREND1"
                    and not self.waiting_for_next_round and len(self.active_trades) == 0
                    and self.balance >= (self.trend_live_stake if self.trading_mode == "LIVE" else self.trend_stake) + 0.05):
                self._trend1_entry(analysis.get("coins", {}), cur_round_ts, now_ts)
            elif self.is_enabled and not self.waiting_for_next_round and len(self.active_trades) < self.max_concurrent_trades and self.balance >= 5.0 and can_stagger_enter:
                all_coins = analysis.get("coins", {})
                cur_round_ts_str = str(cur_round_ts)

                # BTC-Only Mode: Restrict exclusively to BTC (in both LIVE and PAPER mode) for 1-active-trade focus
                if (getattr(self, "btc_only", True) and self.max_concurrent_trades == 1) or self.trading_mode == "LIVE":
                    btc_rd = all_coins.get("BTC")
                    candidate_coins = []
                    if (
                        btc_rd
                        and btc_rd.signal in ["BUY_UP", "BUY_DOWN"]
                        and "BTC" not in self.active_trades
                        and f"{btc_rd.round_id}_BTC" not in self.rejected_rounds
                        and not any(t.round_id.split("-")[-1] == cur_round_ts_str for t in self.trade_history)
                    ):
                        candidate_coins = [btc_rd]
                else:
                    candidate_coins = [
                        rd for sym, rd in all_coins.items()
                        if rd.signal in ["BUY_UP", "BUY_DOWN"]
                        and sym not in self.active_trades
                        and f"{rd.round_id}_{sym}" not in self.rejected_rounds
                        and not any(t.round_id.split("-")[-1] == cur_round_ts_str for t in self.trade_history)
                    ]
                    def _calc_edge(rd):
                        if rd.signal == "BUY_UP": return rd.calculated_prob_up - rd.market_price_up
                        if rd.signal == "BUY_DOWN": return rd.calculated_prob_down - rd.market_price_down
                        return 0.0
                    candidate_coins.sort(key=_calc_edge, reverse=True)

                if candidate_coins:
                    # Enforce strict staggered execution: enter candidate with condition timer & verified edge
                    self._execute_entry(candidate_coins[0])

            return self.get_state()

    # ------------------------------------------------------------ live resting sell order
    def _live_spend(self, px: float) -> float:
        """Dollars a live trend trade spends: the stake, or enough for Polymarket's 5-share order minimum."""
        if not self.trend_live_sell_orders or self.trend_hold_to_close:
            return self.trend_live_stake                         # no resting sell order: no 5-share minimum
        return max(self.trend_live_stake, math.ceil(self.trend_live_min_shares * px * 100) / 100)

    def _place_live_sell_order(self, trade: Btc5mTrade, token_id: str):
        """Right after a live buy: rest a real SELL order for all its shares at the +40% price."""
        trade.sell_token_id = token_id
        if not self.trend_live_sell_orders or self.trend_hold_to_close:
            return                                              # hold to the result: no sell order
        target = self._limit_price(trade, self.trend_take_profit)
        why = None
        if target is None:
            why = "the +40% price would be over 99c, so it holds to the result"
        else:
            res = self.live_executor.execute_live_limit_sell(token_id, trade.shares, target)
            if res.get("ok"):
                trade.sell_order_id, trade.sell_order_price = res["order_id"], target
                trade.sell_order_shares, trade.limit_sold_shares = float(res.get("shares") or trade.shares), 0.0
                trade.reason += f" | Sell order waiting on Polymarket: {trade.sell_order_shares:g} shares at {target * 100:.0f}c (+40%)."
                if self.activity_callback:
                    try:
                        self.activity_callback("5M_SCALP", f"LIVE sell order placed: {trade.sell_order_shares:g} shares at {target * 100:.0f}c",
                                               f"Order {res['order_id']} rests on Polymarket and fills by itself at +40%.", "LIVE_TRADE")
                    except Exception:
                        pass
                return
            why = str(res.get("reason"))
        trade.reason += f" | No sell order ({why}); the bot sells at +40% itself."
        if self.activity_callback:
            try:
                self.activity_callback("5M_SCALP", "LIVE sell order not placed", f"{why}. The bot will sell at +40% itself.", "warning")
            except Exception:
                pass

    def _sync_live_sell_order(self, sym: str, trade: Btc5mTrade, final: bool = False) -> bool:
        """Book whatever the resting sell order has filled since the last look. final=True (round over):
        cancel what is left first. Returns True if the whole trade is now sold and closed."""
        oid = getattr(trade, "sell_order_id", None)
        if not oid or not self.live_executor:
            return False
        now = time.time()
        if not final and now < self._order_check_at.get(oid, 0):
            return False
        self._order_check_at[oid] = now + 2.0
        if final:
            self.live_executor.cancel_live_order(oid)
        info = self.live_executor.get_order_fill(oid)
        if not info.get("ok"):
            return False
        new = min(info["matched"], trade.sell_order_shares) - trade.limit_sold_shares
        if new > 1e-6:
            price = trade.sell_order_price
            frac = min(1.0, new / trade.shares) if trade.shares > 0 else 1.0
            part_cost, part_comm = trade.cost * frac, trade.commission * frac
            part_pnl = new * price - part_cost - part_comm            # makers pay no fee
            trade.shares = max(0.0, trade.shares - new)
            trade.cost -= part_cost
            trade.commission -= part_comm
            trade.limit_sold_shares += new
            trade.closed_early = True
            trade.partial_pnl = getattr(trade, "partial_pnl", 0.0) + part_pnl
            self.balance = round(self.balance + new * price, 4)
            self.realized_pnl = round(self.realized_pnl + part_pnl, 4)
        if final:
            trade.sell_order_id = None
        if trade.shares <= 0.01:                                   # all sold by the order
            self._order_check_at.pop(oid, None)
            trade.pnl = round(getattr(trade, "partial_pnl", 0.0), 2)
            trade.status = "WON" if trade.pnl >= 0 else "LOST"
            trade.settlement_price = trade.sell_order_price
            trade.reason += f" | Sell order filled at {trade.sell_order_price * 100:.0f}c (no fee): {trade.pnl:+.2f}$."
            self.trade_history.insert(0, trade)
            self.active_trades.pop(sym, None)
            self._trade_closed(trade)
            if self.activity_callback:
                try:
                    self.activity_callback("5M_SCALP", f"🎯 LIVE sell order filled: {sym} ({trade.pnl:+.2f}$)", trade.reason,
                                           "success" if trade.pnl >= 0 else "warning")
                except Exception:
                    pass
            return True
        return False

    # ------------------------------------------------------------ day plan: closed trades and reviews
    def _trade_closed(self, trade: Btc5mTrade):
        """A trend trade has closed: count it for the day plan and queue its review for after the round."""
        if not trade.reason.startswith("[TREND1"):
            return
        try:
            round_ts = int(trade.round_id.split("-")[-1])
        except ValueError:
            return
        msg = self.day_guard.record(trade.pnl, time.time(), round_ts)
        self._reviews.append(trade)
        del self._reviews[:-30]
        if msg and self.activity_callback:
            try:
                self.activity_callback("5M_SCALP", "Day plan: " + msg.split(":")[0], msg, "accent")
            except Exception:
                pass

    def _run_reviews(self, now: Optional[float] = None):
        """Review each closed trade once its round is over: where it closed, candles, sell early or not."""
        now = time.time() if now is None else now
        for trade in list(self._reviews):
            try:
                round_ts = int(trade.round_id.split("-")[-1])
            except ValueError:
                self._reviews.remove(trade)
                continue
            if now < round_ts + 300 + 15 or now < self._review_at.get(id(trade), 0):
                continue
            self._review_at[id(trade)] = now + 20
            winner = self._previous_winner(round_ts)
            if winner is None and now < round_ts + 300 + 900:
                continue                                         # result not out yet: try again soon
            snap = trade.entry_snapshot or {"shares": trade.shares, "cost": trade.cost, "commission": trade.commission}
            try:
                trade.review = review_trade(trade.outcome, round_ts, 300, winner, trade.pnl, snap,
                                            bool(trade.closed_early), trade.market_check)
            except Exception:
                continue
            self._reviews.remove(trade)
            self._review_at.pop(id(trade), None)

    def _limit_price(self, trade: Btc5mTrade, pct: float) -> Optional[float]:
        """Price (whole cents, rounded up) at which a no-fee sell of the shares held makes +pct on the stake
        still held; None if that is above 99c (no such order can be placed)."""
        if trade.shares <= 0:
            return None
        cents = math.ceil(((trade.cost + trade.commission + pct * trade.cost) / trade.shares) * 100 - 1e-9)
        return cents / 100 if cents <= 99 else None

    def _sell_half(self, symbol: str, trade: Btc5mTrade, bid: float, maker: bool = False):
        """Paper: sell half of an open trend trade at the bid (or, for a filled limit order, at its price with
        no fee) and book that part's profit now."""
        sold = trade.shares / 2
        exit_fee = 0.0 if maker else self.calculate_polymarket_fee(sold, bid)
        proceeds = sold * bid - exit_fee
        part_cost, part_comm = trade.cost / 2, trade.commission / 2
        part_pnl = proceeds - part_cost - part_comm
        trade.shares -= sold
        trade.cost -= part_cost
        trade.commission -= part_comm
        trade.half_sold = True
        trade.closed_early = True
        trade.partial_pnl = getattr(trade, "partial_pnl", 0.0) + part_pnl
        self.balance = round(self.balance + proceeds, 4)
        self.realized_pnl = round(self.realized_pnl + part_pnl, 4)
        self.total_commissions_paid = round(self.total_commissions_paid + exit_fee, 4)
        trade.reason += f" | Sold half at {bid * 100:.0f}c{' (limit, no fee)' if maker else ''} ({part_pnl:+.2f}$)"
        if self.activity_callback:
            try:
                self.activity_callback("5M_SCALP", f"Trend rule: {'limit sell filled, half' if maker else 'sold half'} on {symbol} at {bid * 100:.0f}c (+30%)",
                                       f"Banked {part_pnl:+.2f}$ on {sold:.2f} shares; the other half waits for +45%.",
                                       "success")
            except Exception:
                pass

    @staticmethod
    def _official_winner(m: Any) -> Optional[str]:
        """Polymarket's official result: from the published start and end prices (Up wins when the end price is
        at or above the start), or a closed market's winner. None until Polymarket has published it."""
        if not isinstance(m, dict) or not m.get("found"):
            return None
        ptb, fin = m.get("price_to_beat"), m.get("final_price")
        if isinstance(ptb, (int, float)) and isinstance(fin, (int, float)) and ptb > 0 and fin > 0:
            return "UP" if fin >= ptb else "DOWN"
        if m.get("closed") is True and m.get("winning_outcome") in ("UP", "DOWN"):
            return m["winning_outcome"]
        return None

    @staticmethod
    def _market_winner(m: Any) -> Optional[str]:
        """The winner the market shows before the official result: the book sits near 0/1 seconds after the
        close. None while it is still undecided."""
        if not isinstance(m, dict) or not m.get("found"):
            return None
        win = m.get("winning_outcome")
        if win in ("UP", "DOWN"):
            return win
        up = m.get("price_up")
        if not isinstance(up, (int, float)) or 0.1 < float(up) < 0.9:
            return None
        return "UP" if float(up) >= 0.5 else "DOWN"

    def _verify_results(self, now: Optional[float] = None):
        """Check trades settled before the official result was out; correct any that were booked wrong."""
        now = time.time() if now is None else now
        for trade in list(self._unverified):
            try:
                round_ts = int(trade.round_id.split("-")[-1])
            except ValueError:
                self._unverified.remove(trade)
                continue
            if now < self._verify_at.get(id(trade), 0):
                continue
            self._verify_at[id(trade)] = now + 20
            try:
                m = self.analyzer.fetch_polymarket_market(trade.symbol, round_ts)
            except Exception:
                m = None
            official = self._official_winner(m)
            if official is None:
                if now > round_ts + 300 + 3600:                  # give up after an hour
                    self._unverified.remove(trade)
                    self._verify_at.pop(id(trade), None)
                    trade.reason += " | Official result not found within an hour; kept as booked."
                continue
            with self.lock:
                self._apply_official(trade, official, m, round_ts)
            if trade in self._unverified:
                self._unverified.remove(trade)
            self._verify_at.pop(id(trade), None)

    def _apply_official(self, trade: Btc5mTrade, official: str, m: Dict[str, Any], round_ts: int):
        """Confirm a booked trade, or correct its result, balance, P&L and day plan to the official result."""
        ptb, fin = m.get("price_to_beat"), m.get("final_price")
        prices = (f" (start ${ptb:,.2f}, end ${fin:,.2f})"
                  if isinstance(ptb, (int, float)) and isinstance(fin, (int, float)) else "")
        self._prev_winner_cache[round_ts] = official
        if official == trade.booked_winner:
            trade.result_basis = "official"
            trade.reason += f" | Confirmed by Polymarket's official result: {official} won{prices}."
            return
        delta = round(trade.shares, 2) if official == trade.outcome else -round(trade.shares, 2)
        old = trade.pnl
        trade.pnl = round(trade.pnl + delta, 2)
        trade.status = "WON" if official == trade.outcome or trade.pnl >= 0 else "LOST"
        if trade.mode != "LIVE":                                # live balance comes from the wallet
            self.balance = round(self.balance + delta, 2)
            self.peak_balance = max(self.peak_balance, self.balance)
        self.realized_pnl = round(self.realized_pnl + delta, 2)
        trade.booked_winner, trade.result_basis = official, "official"
        trade.reason += (f" | CORRECTED by Polymarket's official result: {official} won{prices}; "
                         f"P&L {old:+.2f}$ -> {trade.pnl:+.2f}$.")
        msg = None
        if trade.reason.startswith("[TREND1"):
            msg = self.day_guard.correct(old, trade.pnl, round_ts)
            if trade.review is not None:                        # redo the review with the right result
                trade.review = None
                if trade not in self._reviews:
                    self._reviews.append(trade)
        if self.activity_callback:
            try:
                self.activity_callback("5M_SCALP", f"5M result corrected: {trade.symbol} {trade.status} "
                                       f"({trade.pnl:+.2f}$)", trade.reason, "warning")
                if msg:
                    self.activity_callback("5M_SCALP", "Day plan: " + msg.split(":")[0], msg, "accent")
            except Exception:
                pass

    def _previous_winner(self, round_ts: int) -> Optional[str]:
        """'UP' / 'DOWN' for the BTC round that started at round_ts (from Polymarket; the book sits near
        0/1 once a round has ended, so it is known seconds after the close). None if not known yet."""
        if round_ts in self._prev_winner_cache:
            return self._prev_winner_cache[round_ts]
        try:
            m = self.analyzer.fetch_polymarket_market("BTC", round_ts)
        except Exception:
            return None
        win = self._official_winner(m) or self._market_winner(m)
        if win is None:
            return None
        self._prev_winner_cache[round_ts] = win
        if len(self._prev_winner_cache) > 50:
            self._prev_winner_cache.pop(min(self._prev_winner_cache))
        return win

    def _trend1_entry(self, coins: Dict[str, Any], cur_round_ts: int, now_ts: int):
        """The user's rule (paper only): follow the previous round's winner, $1, only at <= 65c."""
        rd = coins.get("BTC")
        key = f"{cur_round_ts}_TREND1"
        if not rd or key in self.rejected_rounds or now_ts < cur_round_ts + self.trend_min_seconds:
            return
        if any(t.round_id.split("-")[-1] == str(cur_round_ts) for t in self.trade_history):
            return
        if now_ts > cur_round_ts + self.trend_max_seconds:      # joined late (switched on mid-round)
            self.rejected_rounds.add(key)
            if self.activity_callback:
                self.activity_callback("5M_SCALP", "Trend rule: skip round (joined late)",
                                       f"{now_ts - cur_round_ts} s into the round; the rule only buys in the first "
                                       f"{self.trend_max_seconds} s. Waiting for the next round.", "info")
            return
        if getattr(rd, "price_source", "gamma") != "clob":
            return                                              # no live book: no honest fill price
        prev = self._previous_winner(cur_round_ts - 300)
        if prev is None:
            return                                              # try again next tick
        block = self.day_guard.blocked(now_ts, cur_round_ts)
        if block:
            self.rejected_rounds.add(key)                       # sit this round out (logged when it started)
            return
        px = round(rd.market_price_up if prev == "UP" else rd.market_price_down, 3)
        if not self.trend_min_price <= px <= self.trend_max_price:
            self.rejected_rounds.add(key)
            why = (f"above the {self.trend_max_price * 100:.0f}c cap" if px > self.trend_max_price else
                   f"below the {self.trend_min_price * 100:.0f}c minimum (this round is already moving the other way)")
            if self.activity_callback:
                self.activity_callback("5M_SCALP", f"Trend rule: skip round ({prev} costs {px * 100:.0f}c)",
                                       f"Previous round won by {prev}; price {why}.", "info")
            return
        mc = market_check(prev, self.market_minutes, now=now_ts)
        resuming = self.day_guard.enabled and self.day_guard.need_agree
        if resuming and not mc.get("agrees"):
            self.rejected_rounds.add(key)
            if self.activity_callback:
                self.activity_callback("5M_SCALP", f"Day plan: skip round, the market does not agree with {prev} yet",
                                       f"Cool-down is over; the bot waits for the BTC trend to point the same way. {mc['text']}",
                                       "info")
            return
        live = self.trading_mode == "LIVE"
        order_id = None
        if live:
            if not (self.live_executor and self.live_executor.is_live_enabled):
                return
            spend = self._live_spend(px)
            if spend * 1.03 > self.balance:                     # stake plus fee headroom
                return
            token_id = None
            if getattr(rd, "clob_token_ids", None) and len(rd.clob_token_ids) >= 2:
                token_id = rd.clob_token_ids[0] if prev == "UP" else rd.clob_token_ids[1]
            if not token_id:
                ids = (self.analyzer.fetch_polymarket_market("BTC", cur_round_ts) or {}).get("clob_token_ids")
                if ids and len(ids) >= 2:
                    token_id = ids[0] if prev == "UP" else ids[1]
            self.rejected_rounds.add(key)                       # one attempt per round, filled or not
            if not token_id:
                return
            res = self.live_executor.execute_live_market_buy(token_id=str(token_id), usdc_amount=spend,
                                                             max_price=self.trend_max_price)
            if not res.get("ok"):
                if self.activity_callback:
                    self.activity_callback("5M_SCALP", "Trend rule LIVE order not filled", str(res.get("reason")), "warning")
                return
            px = round(float(res.get("price") or px), 4)
            shares = float(res.get("shares") or round(spend / px, 4))
            order_id = res.get("order_id")
        else:
            shares = round(self.trend_stake / px, 2)
        cost = round(shares * px, 4)
        commission = self.calculate_polymarket_fee(shares, px)
        if not live and cost + commission > self.balance:
            return
        self.rejected_rounds.add(key)                           # one trade per round
        self.last_entry_time = time.time()
        self.balance = round(self.balance - cost - commission, 4)
        self.total_commissions_paid = round(self.total_commissions_paid + commission, 4)
        tag = f"[TREND1 LIVE ${cost:.2f}]" if live else f"[TREND1 ${self.trend_stake:g}]"
        reason = (f"{tag} Previous round won by {prev}; buy {prev} @ {px * 100:.0f}c "
                  f"({self.trend_min_price * 100:.0f}-{self.trend_max_price * 100:.0f}c). "
                  + ("Hold to the result: no early sells (hold-to-close)." if self.trend_hold_to_close else
                     "Cash out at +40%, else hold to the result." if live or not self.trend_limit_exits else
                     "Limit sells wait: half at +30%, the rest at +45%; last minute under 30c sells; else hold.")
                  + (f" [LIVE ORDER: {order_id}]" if order_id else ""))
        self.active_trades["BTC"] = Btc5mTrade(
            id=len(self.trade_history) + 1, round_id=rd.round_id, action="BUY", outcome=prev, shares=shares,
            entry_price=px, cost=cost, pnl=0.0, timestamp=datetime.now(timezone.utc).isoformat(), reason=reason,
            symbol="BTC", commission=commission, status="OPEN", order_id=order_id, mode="LIVE" if live else "PAPER",
            market_check=mc, entry_snapshot={"shares": shares, "cost": cost, "commission": commission})
        if resuming:
            self.day_guard.resumed()
            if self.activity_callback:
                self.activity_callback("5M_SCALP", "Day plan: back to trading", f"The market agrees with {prev}. {mc['text']}", "info")
        if live:
            self._place_live_sell_order(self.active_trades["BTC"], str(token_id))
        if self.activity_callback:
            try:
                self.activity_callback("5M_SCALP", f"Trend rule entered{' LIVE' if live else ''}: BUY {prev} on BTC @ {px * 100:.0f}c",
                                       f"${cost:.2f} ({shares} shares), fee ${commission:.3f}. {reason}",
                                       "LIVE_TRADE" if live else "accent")
            except Exception:
                pass

    def _execute_entry(self, r: Btc5mRound):
        """Executes a disciplined $5.00 bet on the highest conviction coin with condition timer tracking."""
        if self.balance < 5.0:
            return  # Strict capital rule: Minimum $5.00 free balance required.

        outcome = "UP" if r.signal == "BUY_UP" else "DOWN"
        market_px = r.market_price_up if outcome == "UP" else r.market_price_down
        # Paper fills happen at the LIVE best ask, the same price a taker order crosses. Without a live
        # book there is no honest fill price, so paper mode stands aside (live mode has its own book check).
        if self.trading_mode != "LIVE" and getattr(r, "price_source", "gamma") != "clob":
            if not getattr(self, "_no_book_notice_sent", False):
                self._no_book_notice_sent = True
                if self.activity_callback:
                    self.activity_callback("5M_SCALP", "Paper entry skipped: no live order book", f"{r.symbol}: price source is '{getattr(r, 'price_source', 'gamma')}', not the CLOB. Stale quotes produce fictional fills.", "warning")
            return
        exec_px = round(market_px, 3)
        if exec_px >= 0.99 or exec_px <= 0.0:
            return

        # Strict risk sizing: $5.00 fixed outlay per coin
        outlay_target = 5.0
        shares = round(outlay_target / exec_px, 1)
        cost = round(shares * exec_px, 2)
        if cost > outlay_target and shares > 0.1:
            shares = round(shares - 0.1, 1)
            cost = round(shares * exec_px, 2)

        # Official Polymarket Parabolic Crypto Taker Fee: C * feeRate * p * (1 - p)
        commission = self.calculate_polymarket_fee(shares, exec_px)
        total_outlay = round(cost + commission, 2)

        if cost < 4.0 or total_outlay > self.balance:
            return

        # LIVE EXECUTION GATEWAY
        live_order_id = None
        if self.trading_mode == "LIVE" and self.live_executor:
            if not self.live_executor.is_live_enabled:
                if self.activity_callback:
                    self.activity_callback("5M_SCALP", f"⚠️ Live Execution Blocked: Live Mode selected but POLYMARKET_LIVE_ENABLED is False.", "WARNING")
                return

            token_id = None
            if r.clob_token_ids and len(r.clob_token_ids) >= 2:
                token_id = r.clob_token_ids[0] if outcome == "UP" else r.clob_token_ids[1]

            if not token_id:
                poly_m = self.analyzer.fetch_polymarket_market(r.symbol, r.start_time)
                c_ids = poly_m.get("clob_token_ids")
                if c_ids and len(c_ids) >= 2:
                    token_id = c_ids[0] if outcome == "UP" else c_ids[1]

            if not token_id:
                if self.activity_callback:
                    self.activity_callback("5M_SCALP", f"⚠️ Order Aborted: No CLOB token ID found on Polymarket for {r.symbol} {outcome}.", "ERROR")
                return

            max_ask_ceiling = 0.82 if "LATE YIELD HARVEST" in r.signal_reason else min(0.60, max(0.55, round(exec_px + 0.04, 2)))
            order_res = self.live_executor.execute_live_5m_order(
                token_id=str(token_id),
                side="BUY",
                shares=shares,
                price=exec_px,
                max_allowed_ask=max_ask_ceiling
            )
            if not order_res.get("ok"):
                self.rejected_rounds.add(f"{r.round_id}_{r.symbol}")
                if self.activity_callback:
                    self.activity_callback("5M_SCALP", f"🛡️ Order Aborted: {order_res.get('reason')}", "WARN")
                return

            live_order_id = order_res.get("order_id")
            if self.activity_callback:
                self.activity_callback("5M_SCALP", f"🟢 LIVE ORDER SUBMITTED: ID {live_order_id} ({shares} shs @ {exec_px*100:.1f}¢)", "LIVE_TRADE")

        self.last_entry_time = time.time()
        self.balance = round(self.balance - total_outlay, 2)
        self.total_commissions_paid = round(self.total_commissions_paid + commission, 3)

        trade = Btc5mTrade(
            id=len(self.trade_history) + 1,
            round_id=r.round_id,
            action="BUY",
            outcome=outcome,
            shares=shares,
            entry_price=exec_px,
            cost=cost,
            pnl=0.0,
            timestamp=datetime.now(timezone.utc).isoformat(),
            reason=f"[{r.symbol} STAGGERED $5 SCALP] {r.signal_reason}" + (f" [LIVE ORDER: {live_order_id}]" if live_order_id else ""),
            symbol=r.symbol,
            spot_price_at_entry=r.spot_price,
            twap_price_at_entry=r.twap_price,
            oracle_lag_at_entry=r.oracle_lag_delta,
            projected_twap=r.projected_twap,
            commission=commission,
            settlement_price=0.0,
            status="OPEN",
            order_id=live_order_id,
            mode=self.trading_mode
        )
        self.active_trades[r.symbol] = trade

        if self.activity_callback:
            try:
                self.activity_callback(
                    category="5M_SCALP",
                    title=f"5M Scalp Entered: BUY {outcome} on {r.symbol}",
                    details=f"Outlay: ${cost:.2f} ({shares} shs @ ${exec_px:.3f}) | Fee: ${commission:.3f} | {r.signal_reason}",
                    level="accent"
                )
            except Exception:
                pass

    def force_settle_expired_trades(self) -> int:
        """Force-settles any active trades that have exceeded their 5-minute expiry window."""
        with self.lock:
            if not self.active_trades:
                return 0
            cur_coins = self.last_analysis.get("coins", {}) if self.last_analysis else {}
            pre_count = len(self.active_trades)
            self._check_settlement(cur_coins)
            return pre_count - len(self.active_trades)

    def _check_settlement(self, current_coins: Any):
        """Settles open trades when the 5-minute round ends or exceeds epoch expiry, aligning with Polymarket."""
        if not self.active_trades:
            return

        now_ts = int(time.time())
        settled_symbols = []
        for sym, trade in list(self.active_trades.items()):
            matching_coin_round = current_coins.get(trade.symbol) if isinstance(current_coins, dict) else current_coins

            coin = trade.symbol
            round_ts_str = trade.round_id.split("-")[-1]
            try:
                round_ts = int(round_ts_str)
            except ValueError:
                round_ts = matching_coin_round.start_time if matching_coin_round else (now_ts // 300) * 300

            # Determine if trade is ready for settlement:
            # 1. Round transitioned on market feed
            round_changed = bool(matching_coin_round and trade.round_id != matching_coin_round.round_id)

            # 2. Live Polymarket round timer hit 0
            round_timer_zero = bool(matching_coin_round and getattr(matching_coin_round, "seconds_remaining", 1) <= 0)

            # 3. Epoch timeout watchdog: if trade was entered > 330s (5.5m) ago in real time, it is objectively expired
            time_since_entry = 0.0
            if trade.timestamp:
                try:
                    dt = datetime.fromisoformat(trade.timestamp)
                    time_since_entry = (datetime.now(timezone.utc) - dt).total_seconds()
                except Exception:
                    pass
            watchdog_expired = (time_since_entry >= 330.0)

            if round_changed or round_timer_zero or watchdog_expired:
                if trade.mode == "LIVE" and getattr(trade, "sell_order_id", None):
                    if self._sync_live_sell_order(sym, trade, final=True):   # cancel the rest, book its fills
                        continue                                           # fully sold by the order
                # 1. Official result if Polymarket has published it (1.5-7 min after the close), else the
                #    order book's (decided seconds after the close); both are better than our own start price.
                poly_res = self.analyzer.fetch_polymarket_market(coin, round_ts) or {}
                official_winner = self._official_winner(poly_res)
                winning_outcome = official_winner or self._market_winner(poly_res)
                basis = "official" if official_winner else ("order book" if winning_outcome else "own price")
                if not winning_outcome and now_ts < round_ts + 300 + self.settle_wait_seconds:
                    continue                                        # book still undecided: wait a little

                # Prefer official price_to_beat from Polymarket if present
                official_strike = poly_res.get("price_to_beat")
                strike_key = f"{coin}_{round_ts}"
                if official_strike and official_strike > 0:
                    strike_px = official_strike
                    self.analyzer._strike_prices[strike_key] = official_strike
                else:
                    default_strike = matching_coin_round.strike_price if matching_coin_round else trade.entry_price
                    strike_px = self.analyzer._strike_prices.get(strike_key, default_strike)

                final_px = 0.0
                if matching_coin_round and matching_coin_round.twap_price > 0:
                    final_px = matching_coin_round.twap_price
                elif official_strike:
                    final_px = self.analyzer.feed.get_price(coin)
                elif matching_coin_round:
                    final_px = matching_coin_round.current_btc_price

                # 2. Fallback to mathematical TWAP resolution if Polymarket has not settled yet
                if not winning_outcome:
                    winning_outcome = "UP" if final_px >= strike_px else "DOWN"

                trade.settlement_price = final_px
                trade.booked_winner, trade.result_basis = winning_outcome, basis
                source_label = {"official": "Polymarket official result",
                                "order book": "the order book (checked later against the official result)",
                                "own price": f"own price ${final_px:,.4f} (checked later against the official result)"}[basis]
                if trade.outcome == winning_outcome:
                    payout = round(trade.shares * 1.0, 2)
                    pnl = round(payout - trade.cost - trade.commission, 2)
                    trade.status = "WON"
                    trade.pnl = round(pnl + getattr(trade, "partial_pnl", 0.0), 2)
                    if self.trading_mode == "LIVE" and self.live_executor:
                        acc = self.live_executor.get_account_status()
                        live_bal = float(acc.get("usdc_balance", 0)) if (acc.get("connected") and acc.get("usdc_balance") is not None) else 0.0
                        if live_bal > 0:
                            self.balance = round(max(live_bal, self.balance + payout), 2)
                        else:
                            self.balance = round(self.balance + payout, 2)
                    else:
                        self.balance = round(self.balance + payout, 2)
                    self.realized_pnl = round(self.realized_pnl + pnl, 2)
                    trade.reason += f" | Settled via {source_label}: Strike ${strike_px:,.4f} -> {winning_outcome} WON (+${pnl:.2f}, fee ${trade.commission:.3f})."
                else:
                    pnl = round(-trade.cost - trade.commission, 2)
                    trade.pnl = round(pnl + getattr(trade, "partial_pnl", 0.0), 2)
                    trade.status = "WON" if trade.pnl >= 0 else "LOST"
                    if self.trading_mode == "LIVE" and self.live_executor:
                        acc = self.live_executor.get_account_status()
                        if acc.get("connected") and acc.get("usdc_balance") is not None:
                            self.balance = round(float(acc.get("usdc_balance")), 2)
                    self.realized_pnl = round(self.realized_pnl + pnl, 2)
                    trade.reason += f" | Settled via {source_label}: Strike ${strike_px:,.4f} -> {winning_outcome} WON (-${abs(pnl):.2f}, incl fee ${trade.commission:.3f})."

                self.peak_balance = max(self.peak_balance, self.balance)
                self.trade_history.insert(0, trade)
                settled_symbols.append(sym)
                if basis != "official":
                    self._unverified.append(trade)
                    del self._unverified[:-30]
                self._trade_closed(trade)

                if self.activity_callback:
                    try:
                        lvl = "success" if trade.status == "WON" else "danger"
                        self.activity_callback(
                            category="5M_SCALP",
                            title=f"5M Scalp Settled: {trade.symbol} {trade.status} ({'+' if trade.pnl >= 0 else ''}${trade.pnl:.2f})",
                            details=trade.reason,
                            level=lvl
                        )
                    except Exception:
                        pass

        for sym in settled_symbols:
            if sym in self.active_trades:
                del self.active_trades[sym]

    def _check_dynamic_exits(self, coins_data: Dict[str, Any]):
        """Evaluates active positions for Auto Take-Profit, Quick-Pop Cashout, and Expiry Wick Protection."""
        active_syms = list(self.active_trades.keys())
        for sym in active_syms:
            if sym not in self.active_trades:
                continue
            trade = self.active_trades[sym]
            c_round = coins_data.get(sym)
            if not c_round:
                continue
            try:
                c_start = getattr(c_round, "start_time", None)
                if isinstance(c_start, (int, float)) and c_start > int(trade.round_id.split("-")[-1]):
                    continue                                    # prices are for a later round: waiting to settle
            except ValueError:
                pass

            cur_px = c_round.market_price_up if trade.outcome == "UP" else c_round.market_price_down
            top_bid = 0.0
            # Paper exits are priced at the live best bid (what a seller actually receives), never the ask.
            if trade.mode != "LIVE" and getattr(c_round, "price_source", "gamma") == "clob":
                live_bid = c_round.bid_up if trade.outcome == "UP" else c_round.bid_down
                if live_bid and live_bid > 0:
                    cur_px = live_bid
                    top_bid = live_bid

            # Real-Time CLOB Orderbook Check: In live mode, read top executable bid for selling into pops
            if trade.mode == "LIVE" and self.live_executor and getattr(self.live_executor, "client", None) and c_round.clob_token_ids:
                try:
                    tok_id = c_round.clob_token_ids[0] if trade.outcome == "UP" else c_round.clob_token_ids[1]
                    ob = self.live_executor.client.get_order_book(str(tok_id))
                    bids = [float(b["price"]) for b in ob.get("bids", []) if float(b.get("price", 0)) > 0]
                    if bids:
                        top_bid = max(bids)
                except Exception:
                    pass

            trade_age_seconds = 0.0
            if trade.timestamp:
                try:
                    dt = datetime.fromisoformat(trade.timestamp)
                    trade_age_seconds = (datetime.now(timezone.utc) - dt).total_seconds()
                except Exception:
                    pass

            sec_rem = getattr(c_round, "seconds_remaining", 300)

            # --- LIVE TRADING EXECUTION RULES ---
            # On live Polymarket CLOB, early cashouts require a real counterparty bid.
            # Never exit early on theoretical prices if no marketable bid exists.
            # Hold to resolution for guaranteed 100¢ ($1.00) settlement payout without spread penalty.
            if trade.mode == "LIVE" and trade.reason.startswith("[TREND1") and getattr(trade, "sell_order_id", None):
                self._sync_live_sell_order(sym, trade)                  # the order on Polymarket does the selling
                continue
            if trade.mode == "LIVE" and trade.reason.startswith("[TREND1"):
                if self.trend_hold_to_close:
                    continue                                     # held to the result, like paper
                if top_bid > 0:                                  # the user's rule: +40% on the stake, else hold
                    value = trade.shares * top_bid - self.calculate_polymarket_fee(trade.shares, top_bid)
                    if value - trade.cost - trade.commission >= self.trend_take_profit * trade.cost:
                        self.cashout_trade(sym, reason="TREND1_TAKE_PROFIT", exit_price=top_bid)
                continue
            if trade.mode == "LIVE":
                if top_bid > 0:
                    floating_val = round(trade.shares * top_bid, 2)
                    exit_comm = self.calculate_polymarket_fee(trade.shares, top_bid)
                    net_profit = round(floating_val - trade.cost - trade.commission - exit_comm, 2)

                    # 1. ⚡ Fast $1.00 - $2.00 Profit Lock:
                    # Cash out immediately the moment live CLOB bid guarantees >= +$1.00 net profit (+20% to +40% on $5)!
                    if net_profit >= 1.00:
                        self.cashout_trade(sym, reason="AUTO_QUICK_POP", exit_price=top_bid)
                        continue

                    # 2. 🎯 Big Surge Ceiling (>= 80¢ or net profit >= +$2.00)
                    if top_bid >= 0.80 or net_profit >= 2.00:
                        self.cashout_trade(sym, reason="AUTO_TAKE_PROFIT", exit_price=top_bid)
                        continue

                # 3. 🛡️ True Emergency Stop-Loss:
                # Only if consensus probability collapsed <= 18¢ AND a reasonable bid >= 12¢ exists
                if cur_px <= 0.18 and top_bid >= 0.12:
                    self.cashout_trade(sym, reason="AUTO_STOP_LOSS", exit_price=top_bid)
                    continue

                # Otherwise: HOLD TO RESOLUTION to claim full $1.00 payout at the 5-minute mark!
                continue

            # --- PAPER SIMULATION EXECUTION RULES ---
            if trade.reason.startswith("[TREND1") and self.trend_hold_to_close:
                continue                                         # hold-to-close trial: settle at the result
            if trade.reason.startswith("[TREND1") and top_bid > 0 and self.trend_limit_exits:
                if not getattr(trade, "half_sold", False):
                    t1 = self._limit_price(trade, self.trend_half_at)
                    if t1 is not None and top_bid >= t1:
                        self._sell_half(sym, trade, t1, maker=True)     # resting order for half filled at t1
                if getattr(trade, "half_sold", False):
                    t2 = self._limit_price(trade, self.trend_rest_at)
                    if t2 is not None and top_bid >= t2:              # resting order for the rest filled at t2
                        self.cashout_trade(sym, reason="TREND1_LIMIT_SELL", exit_price=t2, maker=True)
                        continue
                if sec_rem <= self.trend_late_exit_seconds and top_bid < self.trend_late_exit_price:
                    self.cashout_trade(sym, reason="TREND1_LATE_EXIT", exit_price=top_bid)   # cancel orders, sell at bid
                continue                                         # otherwise the orders keep waiting
            if trade.reason.startswith("[TREND1") and top_bid > 0:
                outlay = trade.cost + trade.commission
                value = trade.shares * top_bid - self.calculate_polymarket_fee(trade.shares, top_bid)
                gain = (value - outlay) / trade.cost if trade.cost > 0 else 0.0   # on the stake still held, after fees
                if not getattr(trade, "half_sold", False):
                    if gain >= self.trend_half_at:
                        self._sell_half(sym, trade, top_bid)     # +30%: bank half the shares
                        continue
                elif gain >= self.trend_rest_at:
                    self.cashout_trade(sym, reason="TREND1_TAKE_PROFIT", exit_price=top_bid)   # +45%: sell the rest
                    continue
                if sec_rem <= self.trend_late_exit_seconds and top_bid < self.trend_late_exit_price:
                    self.cashout_trade(sym, reason="TREND1_LATE_EXIT", exit_price=top_bid)
                continue                                         # otherwise hold to the result
            if self.paper_exit_mode != "SCALP":
                continue                    # HOLD: no early exits; settles at the 5-minute result
            # For taking profit in paper simulation:
            eval_px = max(cur_px, top_bid)
            gain = eval_px - trade.entry_price
            is_profitable = (gain >= 0.005)
            pop_exit_px = top_bid if (top_bid > trade.entry_price) else cur_px

            # Dynamic Stop-Loss threshold (strictly evaluated on true market price, NEVER on lowball orderbook bids):
            sl_cutoff = 0.50 if (trade.entry_price >= 0.65 or "LATE YIELD HARVEST" in trade.reason) else 0.28

            # 1. Full Win Ceiling (>= 88¢)
            if eval_px >= 0.88:
                self.cashout_trade(sym, reason="AUTO_TAKE_PROFIT", exit_price=pop_exit_px)
            # 2. ⚡ Fast Quick-Pop Auto Take-Profit:
            # - Early Scalps (entry <= 55¢): Any pop >= +8¢ or reaching >= 65¢ in profit -> LOCK IN PROFIT!
            # - Late Yield Harvest (entry > 55¢): Any pop >= +6¢ or reaching >= 84¢ -> LOCK IN PROFIT!
            elif is_profitable and (
                (trade.entry_price <= 0.55 and (gain >= 0.08 or eval_px >= 0.65)) or
                (trade.entry_price > 0.55 and (gain >= 0.06 or eval_px >= 0.84))
            ):
                self.cashout_trade(sym, reason="AUTO_QUICK_POP", exit_price=pop_exit_px)
            # 3. ⚡ 45-60s Quick Time Scalp:
            # If trade has been open >= 45 seconds and has gained >= +4¢, bank the profit!
            elif trade_age_seconds >= 45.0 and gain >= 0.04:
                self.cashout_trade(sym, reason="AUTO_QUICK_POP", exit_price=pop_exit_px)
            # 4. ⚡ 90s Early Win Lock:
            # If trade has been open >= 90 seconds and is in any profit (gain >= +2¢), exit immediately!
            elif trade_age_seconds >= 90.0 and gain >= 0.02:
                self.cashout_trade(sym, reason="AUTO_QUICK_POP", exit_price=pop_exit_px)
            # 5. 🛡️ 120-Second Max Hold Guard (Anti-Noose Trap):
            # Never hold a scalper trade past 2 minutes into the candle.
            # If after 120s price is in profit or break-even, cash out to prevent expiry reversal!
            elif trade_age_seconds >= 120.0 and is_profitable:
                self.cashout_trade(sym, reason="AUTO_QUICK_POP", exit_price=pop_exit_px)
            # 6. 🛡️ Pre-Expiry Wick Shield:
            # If <= 45s remain in the 5-minute round and trade is in profit, cash out immediately before the closing wick!
            elif sec_rem <= 45 and is_profitable:
                self.cashout_trade(sym, reason="AUTO_QUICK_POP", exit_price=pop_exit_px)
            # 7. 🛡️ Auto Stop-Loss Bailout:
            # Evaluated strictly against true consensus market price (cur_px), NEVER lowball orderbook bids!
            elif cur_px <= sl_cutoff:
                self.cashout_trade(sym, reason="AUTO_STOP_LOSS", exit_price=cur_px)

    def cashout_trade(self, symbol: str, reason: str = "MANUAL", exit_price: Optional[float] = None,
                      maker: bool = False) -> Optional[Dict[str, Any]]:
        """Allows selling/cashing out an active trade early at the current live floating market odds."""
        cb_payload = None
        already_sold = False
        t0 = self.active_trades.get(symbol)
        if t0 is not None and t0.mode == "LIVE" and t0.reason.startswith("[TREND1"):
            # Real money: market sell sized in shares; record the cash-out only if the exchange confirms it.
            if time.time() < self._sell_retry_at.get(symbol, 0):
                return {"ok": False, "reason": "waiting before retrying a failed sale"}
            token_id = None
            c_round = (self.last_analysis or {}).get("coins", {}).get(symbol) if self.last_analysis else None
            if c_round and getattr(c_round, "clob_token_ids", None) and len(c_round.clob_token_ids) >= 2:
                token_id = c_round.clob_token_ids[0] if t0.outcome == "UP" else c_round.clob_token_ids[1]
            ref = exit_price
            if ref is None and c_round is not None:              # the Cash out button: sell at today's best bid
                bid = c_round.bid_up if t0.outcome == "UP" else c_round.bid_down
                ref = float(bid) if bid else None                # (user's choice 2026-11-29: also at a loss)
            if not (token_id and self.live_executor):
                res = {"ok": False, "reason": "no token id for the sale"}
            elif ref is None:
                res = {"ok": False, "reason": "no live bid for this side right now"}
            else:
                res = self.live_executor.execute_live_market_sell(str(token_id), t0.shares, max(0.01, ref - 0.02))
            if not res.get("ok"):
                self._sell_retry_at[symbol] = time.time() + 15
                if self.activity_callback:
                    try:
                        self.activity_callback("5M_SCALP", f"Live cash-out not filled: {symbol}",
                                               f"{res.get('reason')} Still holding; it settles at the result.", "warning")
                    except Exception:
                        pass
                return {"ok": False, "symbol": symbol, "reason": res.get("reason")}
            already_sold = True
            if res.get("price"):
                exit_price = float(res["price"])
        with self.lock:
            trade = self.active_trades.get(symbol)
            if not trade:
                return None

            if exit_price is not None:
                cur_px = exit_price
            else:
                cur_px = trade.entry_price
                if self.last_analysis and "coins" in self.last_analysis:
                    c_round = self.last_analysis["coins"].get(symbol)
                    if c_round:
                        cur_px = c_round.market_price_up if trade.outcome == "UP" else c_round.market_price_down
                        live_bid = c_round.bid_up if trade.outcome == "UP" else c_round.bid_down
                        if trade.mode != "LIVE" and getattr(c_round, "price_source", "gamma") == "clob" and live_bid:
                            cur_px = live_bid

            # LIVE SELL EXECUTION
            if trade.mode == "LIVE" and not already_sold and self.live_executor and self.live_executor.is_live_enabled:
                token_id = None
                if self.last_analysis and "coins" in self.last_analysis:
                    c_round = self.last_analysis["coins"].get(symbol)
                    if c_round and c_round.clob_token_ids and len(c_round.clob_token_ids) >= 2:
                        token_id = c_round.clob_token_ids[0] if trade.outcome == "UP" else c_round.clob_token_ids[1]
                if token_id:
                    try:
                        self.live_executor.execute_live_5m_order(
                            token_id=str(token_id),
                            side="SELL",
                            shares=trade.shares,
                            price=cur_px
                        )
                    except Exception as ex:
                        logger.error(f"Live cashout sell failed for {symbol}: {ex}")

            floating_val = round(trade.shares * cur_px, 2)
            exit_comm = 0.0 if maker else self.calculate_polymarket_fee(trade.shares, cur_px)   # makers pay no fee
            pnl = round(floating_val - trade.cost - trade.commission - exit_comm, 2)
            total_pnl = round(pnl + getattr(trade, "partial_pnl", 0.0), 2)   # include a half sold earlier

            trade.settlement_price = cur_px
            trade.status = "WON" if total_pnl >= 0 else "LOST"
            trade.pnl = total_pnl
            self.balance = round(self.balance + floating_val - exit_comm, 2)
            self.peak_balance = max(self.peak_balance, self.balance)
            self.realized_pnl = round(self.realized_pnl + pnl, 2)
            self.total_commissions_paid = round(self.total_commissions_paid + exit_comm, 3)

            if reason == "AUTO_TAKE_PROFIT":
                trade.reason += f" | Auto Take-Profit Hit @ {cur_px*100:.0f}¢: Locked in +${pnl:.2f}."
                title = f"🎯 Auto Take-Profit: {trade.symbol} (+${pnl:.2f})"
                lvl = "success"
            elif reason == "AUTO_QUICK_POP":
                pct_str = f"+{(pnl / max(0.01, trade.cost)) * 100:.1f}%"
                trade.reason += f" | ⚡ 1-Minute Quick-Pop Cashout @ {cur_px*100:.0f}¢: Banked +${pnl:.2f} ({pct_str})."
                title = f"⚡ 1-Minute Quick-Pop: {trade.symbol} (+${pnl:.2f})"
                lvl = "success"
            elif reason == "TREND1_LIMIT_SELL":
                trade.reason += f" | Limit sell filled @ {cur_px*100:.0f}¢ (no fee): {'+' if pnl >= 0 else ''}${pnl:.2f} on the rest."
                title = f"🎯 Limit sell filled: {trade.symbol} ({'+' if total_pnl >= 0 else ''}${total_pnl:.2f})"
                lvl = "success" if total_pnl >= 0 else "warning"
            elif reason == "AUTO_STOP_LOSS":
                trade.reason += f" | Auto Stop-Loss Bailout @ {cur_px*100:.0f}¢: Salvaged ${floating_val:.2f} (Loss capped at -${abs(pnl):.2f})."
                title = f"🛡️ Auto Stop-Loss Bailout: {trade.symbol} (-${abs(pnl):.2f})"
                lvl = "warning"
            else:
                trade.reason += f" | Early Cashout @ {cur_px*100:.1f}¢: Locked in {'+' if pnl >= 0 else ''}${pnl:.2f}."
                title = f"💰 Early Cashout: {trade.symbol} ({'+' if pnl>=0 else ''}${pnl:.2f})"
                lvl = "success" if pnl >= 0 else "warning"

            trade.closed_early = True
            self.trade_history.insert(0, trade)
            del self.active_trades[symbol]
            self._trade_closed(trade)

            cb_payload = ("5M_SCALP", title, trade.reason, lvl)

        if cb_payload and self.activity_callback:
            try:
                self.activity_callback(*cb_payload)
            except Exception:
                pass

        return {"ok": True, "symbol": symbol, "pnl": pnl, "cashout_value": floating_val, "reason": reason}

    def get_state(self) -> Dict[str, Any]:
        """Returns JSON state for the 4-coin frontend dashboard."""
        coins_dict = {}
        best_round_dict = None

        if self.last_analysis:
            best_r = self.last_analysis.get("best_round")
            if best_r:
                best_round_dict = {
                    "round_id": best_r.round_id,
                    "symbol": best_r.symbol,
                    "slug": best_r.slug,
                    "title": best_r.title,
                    "strike_price": best_r.strike_price,
                    "current_btc_price": best_r.current_btc_price,
                    "spot_price": best_r.spot_price,
                    "twap_price": best_r.twap_price,
                    "oracle_lag_delta": best_r.oracle_lag_delta,
                    "projected_twap": best_r.projected_twap,
                    "price_delta": best_r.price_delta,
                    "seconds_remaining": best_r.seconds_remaining,
                    "market_price_up": best_r.market_price_up,
                    "market_price_down": best_r.market_price_down,
                    "bid_up": getattr(best_r, "bid_up", 0.0),
                    "bid_down": getattr(best_r, "bid_down", 0.0),
                    "price_source": getattr(best_r, "price_source", "gamma"),
                    "oracle_source": getattr(best_r, "oracle_source", "binance"),
                    "official_strike": getattr(best_r, "official_strike", None),
                    "strike_source": getattr(best_r, "strike_source", "guess"),
                    "calculated_prob_up": best_r.calculated_prob_up,
                    "calculated_prob_down": best_r.calculated_prob_down,
                    "z_score": best_r.z_score,
                    "ict_fvg_status": best_r.ict_fvg_status,
                    "signal": best_r.signal,
                    "signal_reason": best_r.signal_reason
                }

            all_c = self.last_analysis.get("coins", {})
            now_ts = int(time.time())
            cur_round_ts = (now_ts // 300) * 300
            for sym, r in all_c.items():
                slug = r.slug or r.round_id or f"{sym.lower()}-updown-5m-{cur_round_ts}"
                poly_url = f"https://polymarket.com/event/{slug}"

                # Generate next 5 scheduled rounds with direct links for this coin
                coin_next_rounds = []
                for i in range(1, 6):
                    u_ts = cur_round_ts + (i * 300)
                    u_slug = f"{sym.lower()}-updown-5m-{u_ts}"
                    start_str = time.strftime('%H:%M', time.gmtime(u_ts))
                    starts_in = max(0, u_ts - now_ts)
                    coin_next_rounds.append({
                        "slug": u_slug,
                        "timestamp": u_ts,
                        "label": f"+{i*5}m",
                        "time_utc": f"{start_str} UTC",
                        "starts_in_seconds": starts_in,
                        "status": f"in {starts_in // 60}m {starts_in % 60}s",
                        "url": f"https://polymarket.com/event/{u_slug}"
                    })

                coins_dict[sym] = {
                    "symbol": sym,
                    "round_id": r.round_id,
                    "slug": slug,
                    "polymarket_url": poly_url,
                    "next_rounds": coin_next_rounds,
                    "strike_price": r.strike_price,
                    "current_price": r.current_btc_price,
                    "spot_price": r.spot_price,
                    "twap_price": r.twap_price,
                    "oracle_lag_delta": r.oracle_lag_delta,
                    "projected_twap": r.projected_twap,
                    "price_delta": r.price_delta,
                    "seconds_remaining": r.seconds_remaining,
                    "market_price_up": r.market_price_up,
                    "market_price_down": r.market_price_down,
                    "bid_up": getattr(r, "bid_up", 0.0),
                    "bid_down": getattr(r, "bid_down", 0.0),
                    "price_source": getattr(r, "price_source", "gamma"),
                    "oracle_source": getattr(r, "oracle_source", "binance"),
                    "official_strike": getattr(r, "official_strike", None),
                    "strike_source": getattr(r, "strike_source", "guess"),
                    "calculated_prob_up": r.calculated_prob_up,
                    "calculated_prob_down": r.calculated_prob_down,
                    "z_score": r.z_score,
                    "signal": r.signal,
                    "signal_reason": r.signal_reason
                }

        active_trades_list = []
        for t in self.active_trades.values():
            cur_px = t.entry_price
            if self.last_analysis and "coins" in self.last_analysis:
                c_round = self.last_analysis["coins"].get(t.symbol)
                if c_round:
                    cur_px = c_round.market_price_up if t.outcome == "UP" else c_round.market_price_down

            floating_val = round(t.shares * cur_px, 2)
            floating_pnl = round(floating_val - t.cost - t.commission, 2)
            floating_pct = round((floating_pnl / t.cost) * 100, 1) if t.cost > 0 else 0.0

            active_trades_list.append({
                "round_id": t.round_id,
                "symbol": t.symbol,
                "outcome": t.outcome,
                "shares": t.shares,
                "entry_price": t.entry_price,
                "current_price": cur_px,
                "cost": t.cost,
                "floating_value": floating_val,
                "floating_pnl": floating_pnl,
                "floating_pnl_pct": floating_pct,
                "spot_price_at_entry": t.spot_price_at_entry,
                "twap_price_at_entry": t.twap_price_at_entry,
                "oracle_lag_at_entry": t.oracle_lag_at_entry,
                "projected_twap": t.projected_twap,
                "commission": t.commission,
                "timestamp": t.timestamp,
                "reason": t.reason,
                "order_id": getattr(t, "order_id", None),
                "mode": getattr(t, "mode", "PAPER"),
                "market_check": t.market_check,
            })
        active_trade_dict = active_trades_list[0] if active_trades_list else None

        total_trades = len(self.trade_history)
        wins = sum(1 for t in self.trade_history if t.status == "WON")
        losses = sum(1 for t in self.trade_history if t.status == "LOST")
        win_rate = round((wins / total_trades) * 100, 1) if total_trades > 0 else 0.0

        # Per-coin breakdown
        coin_stats = {}
        for c in ["BTC", "ETH", "SOL", "XRP"]:
            c_trades = [t for t in self.trade_history if t.symbol == c]
            c_wins = sum(1 for t in c_trades if t.status == "WON")
            c_losses = sum(1 for t in c_trades if t.status == "LOST")
            c_pnl = sum(t.pnl for t in c_trades)
            c_comm = sum(t.commission for t in c_trades)
            c_win_rate = round((c_wins / len(c_trades)) * 100, 1) if c_trades else 0.0
            coin_stats[c] = {
                "trades": len(c_trades),
                "wins": c_wins,
                "losses": c_losses,
                "win_rate": c_win_rate,
                "pnl": round(c_pnl, 2),
                "commissions_paid": round(c_comm, 3)
            }

        upcoming_list = self.last_analysis.get("upcoming_rounds", []) if self.last_analysis else []

        stagger_rem = 0
        if len(self.active_trades) == 1 and self.last_entry_time > 0:
            stagger_rem = max(0, int(self.stagger_interval_seconds - (time.time() - self.last_entry_time)))

        # Default real-time timeline for BTC 5M
        timeline_data = {}
        try:
            timeline_data = self.analyzer.get_polymarket_timeline("BTC", "5m")
        except Exception:
            pass

        # Live balance sync when operating in LIVE mode
        if self.trading_mode == "LIVE" and self.live_executor:
            try:
                acc = self.live_executor.get_account_status()
                if acc.get("connected") and acc.get("usdc_balance") is not None:
                    self.balance = round(float(acc.get("usdc_balance")), 2)
            except Exception:
                pass

        return {
            "is_enabled": self.is_enabled,
            "live_book": ({"healthy": self.analyzer.live_book.healthy(), "messages": self.analyzer.live_book.messages}
                          if getattr(self.analyzer, "live_book", None) is not None else None),
            "trading_mode": self.trading_mode,
            "max_concurrent_trades": self.max_concurrent_trades,
            "waiting_for_next_round": self.waiting_for_next_round,
            "target_round_ts": self.target_round_ts,
            "upcoming_rounds": upcoming_list,
            "timeline": timeline_data,
            "stagger_timer_remaining": stagger_rem,
            "stagger_interval_seconds": self.stagger_interval_seconds,
            "balance": round(self.balance, 2),
            "day_plan": self.day_guard.state(),
            "trend_hold_to_close": self.trend_hold_to_close,
            "realized_pnl": round(self.realized_pnl, 2),
            "total_commissions_paid": round(self.total_commissions_paid, 3),
            "win_rate": win_rate,
            "total_trades": total_trades,
            "total_won": wins,
            "total_lost": losses,
            "round": best_round_dict,
            "predictions": self.last_analysis.get("predictions", {}) if self.last_analysis else {},
            "coins": coins_dict,
            "coin_stats": coin_stats,
            "active_trade": active_trade_dict,
            "active_trades": active_trades_list,
            "history": [
                {
                    "id": t.id,
                    "round_id": t.round_id,
                    "symbol": t.symbol,
                    "outcome": t.outcome,
                    "shares": t.shares,
                    "entry_price": t.entry_price,
                    "cost": t.cost,
                    "commission": t.commission,
                    "spot_price_at_entry": t.spot_price_at_entry,
                    "twap_price_at_entry": t.twap_price_at_entry,
                    "settlement_price": t.settlement_price,
                    "pnl": t.pnl,
                    "status": t.status,
                    "timestamp": t.timestamp,
                    "reason": t.reason,
                    "mode": t.mode,
                    "market_check": t.market_check,
                    "review": t.review,
                    "closed_early": t.closed_early,
                    "result_basis": t.result_basis,
                }
                for t in self.trade_history[:30]
            ]
        }


# Alias for backwards compatibility
Btc5mPaperScalper = MultiCryptoPaperScalper
