import time
import unittest
from unittest.mock import MagicMock

from polymarket_sentinel.crypto_5m.models import Btc5mRound
from polymarket_sentinel.crypto_5m.paper_scalper import Btc5mPaperScalper
from unittest.mock import patch as _patch

_no_net = _patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()                      # the market check and reviews read candles: no network in tests


def tearDownModule():
    _no_net.stop()


def rd(round_ts, up_ask, down_ask, up_bid=0.0, down_bid=0.0):
    return Btc5mRound(price_source="clob", round_id=f"btc-updown-5m-{round_ts}", slug="m", title="BTC",
                      strike_price=60000.0, current_btc_price=60000.0, price_delta=0.0, start_time=round_ts,
                      end_time=round_ts + 300, seconds_remaining=200, market_price_up=up_ask, market_price_down=down_ask,
                      calculated_prob_up=0.5, calculated_prob_down=0.5, z_score=0.0, ict_fvg_status="NEUTRAL",
                      signal="ABSTAIN", signal_reason="", symbol="BTC", bid_up=up_bid, bid_down=down_bid)


class TestTrend1(unittest.TestCase):
    def setUp(self):
        self.an = MagicMock()
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=50.0, auto_start=False)
        self.s.is_enabled = True
        self.s.trend_stake = 1.0                             # the rule's tests use $1; size is tested separately
        self.s.trend_hold_to_close = False                   # these tests cover the exit rules themselves
        self.ts = 1795700100 - 1795700100 % 300

    def test_paper_stake_is_10_and_live_stays_1(self):
        s = Btc5mPaperScalper(self.an, initial_bankroll=200.0, auto_start=False)
        self.assertEqual((s.trend_stake, s.trend_live_stake), (10.0, 2.0))
        s.is_enabled = True
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "UP"}
        s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 12)
        self.assertAlmostEqual(s.active_trades["BTC"].cost, 10.0, places=1)
        self.assertTrue(s.active_trades["BTC"].reason.startswith("[TREND1 $10]"))

    def prev(self, winner):
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": winner}

    def test_default_is_the_trend_rule(self):
        self.assertEqual(self.s.paper_strategy, "TREND1")

    def test_buys_previous_winner_with_one_dollar(self):
        self.prev("UP")
        self.s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 40)
        t = self.s.active_trades["BTC"]
        self.assertEqual((t.outcome, t.entry_price), ("UP", 0.55))
        self.assertAlmostEqual(t.cost, 1.0, places=2)
        self.an.fetch_polymarket_market.assert_called_with("BTC", self.ts - 300)

    def test_skips_above_cap_and_before_10s(self):
        self.prev("DOWN")
        self.s._trend1_entry({"BTC": rd(self.ts, 0.13, 0.88)}, self.ts, self.ts + 5)
        self.assertEqual(self.s.active_trades, {})                      # too early (decides from 10 s)
        self.s._trend1_entry({"BTC": rd(self.ts, 0.13, 0.88)}, self.ts, self.ts + 12)
        self.assertEqual(self.s.active_trades, {})                      # 88c > 85c cap
        self.s._trend1_entry({"BTC": rd(self.ts, 0.30, 0.60)}, self.ts, self.ts + 60)
        self.assertEqual(self.s.active_trades, {})                      # one decision per round

    def test_skips_a_round_joined_late(self):
        self.prev("UP")                                      # 2026-11-29: switched on mid-round, bought at 151 s
        self.s._trend1_entry({"BTC": rd(self.ts, 0.78, 0.23)}, self.ts, self.ts + 151)
        self.assertEqual(self.s.active_trades, {})
        self.assertIn(f"{self.ts}_TREND1", self.s.rejected_rounds)
        nxt = self.ts + 300                                  # the next round is traded as normal
        self.s._trend1_entry({"BTC": rd(nxt, 0.60, 0.41)}, nxt, nxt + 12)
        self.assertIn("BTC", self.s.active_trades)

    def test_skips_sides_under_the_minimum(self):
        self.prev("DOWN")                                    # 2026-11-26 06:20: DOWN at 17c while BTC was +$54
        self.s._trend1_entry({"BTC": rd(self.ts, 0.86, 0.17)}, self.ts, self.ts + 51)
        self.assertEqual(self.s.active_trades, {})
        self.assertIn(f"{self.ts}_TREND1", self.s.rejected_rounds)
        self.s.rejected_rounds.clear()
        self.s._trend1_entry({"BTC": rd(self.ts, 0.63, 0.38)}, self.ts, self.ts + 11)
        self.assertEqual(self.s.active_trades, {})          # 38c (the 08:00 loss) is now skipped too
        self.s.rejected_rounds.clear()
        self.s._trend1_entry({"BTC": rd(self.ts, 0.51, 0.50)}, self.ts, self.ts + 11)
        self.assertIn("BTC", self.s.active_trades)          # exactly 50c is allowed

    def test_sells_half_at_30_percent_and_rest_at_45(self):
        self.s.trend_limit_exits = False                     # the market-sell (taker) version of the exits
        self.prev("UP")
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        t = self.s.active_trades["BTC"]
        start_bal = self.s.balance
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.68, 0.33, up_bid=0.67, down_bid=0.32)})
        self.assertFalse(getattr(t, "half_sold", False))                  # +29%: hold
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.20, 0.81, up_bid=0.18, down_bid=0.80)})
        self.assertFalse(getattr(t, "half_sold", False))                  # dip: no stop, hold
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.71, 0.30, up_bid=0.70, down_bid=0.29)})
        self.assertTrue(t.half_sold)                                      # +34%: half sold
        self.assertAlmostEqual(t.shares, 1.0)
        self.assertGreater(self.s.balance, start_bal)
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.75, 0.26, up_bid=0.74, down_bid=0.25)})
        self.assertIn("BTC", self.s.active_trades)                        # rest +42%: keep
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.77, 0.24, up_bid=0.76, down_bid=0.23)})
        self.assertNotIn("BTC", self.s.active_trades)                     # rest +46%: sold
        done = self.s.trade_history[0]
        self.assertGreater(done.pnl, 0.38)                                # both halves counted in the result
        self.assertEqual(done.status, "WON")

    def test_half_sold_then_lost_counts_the_banked_half(self):
        self.prev("UP")
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.71, 0.30, up_bid=0.70, down_bid=0.29)})
        t = self.s.active_trades["BTC"]
        self.assertTrue(t.half_sold)
        part = t.partial_pnl
        late = rd(self.ts, 0.21, 0.80, up_bid=0.20, down_bid=0.79)
        late.seconds_remaining = 40
        self.s._check_dynamic_exits({"BTC": late})                        # reversal: rest sold at 20c late
        done = self.s.trade_history[0]
        self.assertAlmostEqual(done.pnl, round(part + (1.0 * 0.20 - 0.05 * 0.2 * 0.8 - 0.5 - t.commission), 2), places=2)
        self.assertGreater(done.pnl, -0.5)                                # far less than losing the whole $1

    def test_late_exit_sells_under_30c_in_the_last_minute(self):
        self.prev("UP")
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        early = rd(self.ts, 0.26, 0.75, up_bid=0.25, down_bid=0.74)
        early.seconds_remaining = 120
        self.s._check_dynamic_exits({"BTC": early})
        self.assertIn("BTC", self.s.active_trades)                     # 25c but 2 minutes left: hold
        late_ok = rd(self.ts, 0.36, 0.65, up_bid=0.35, down_bid=0.64)
        late_ok.seconds_remaining = 50
        self.s._check_dynamic_exits({"BTC": late_ok})
        self.assertIn("BTC", self.s.active_trades)                     # last minute but 35c: hold
        late = rd(self.ts, 0.21, 0.80, up_bid=0.20, down_bid=0.79)
        late.seconds_remaining = 45
        self.s._check_dynamic_exits({"BTC": late})
        self.assertNotIn("BTC", self.s.active_trades)                  # last minute and 20c: sold
        self.assertAlmostEqual(self.s.trade_history[0].settlement_price, 0.20)

    def test_unknown_previous_result_waits(self):
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": None, "price_up": 0.5}
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 40)
        self.assertEqual(self.s.active_trades, {})
        self.assertNotIn(f"{self.ts}_TREND1", self.s.rejected_rounds)  # retried next tick


if __name__ == "__main__":
    unittest.main()


class TestTrend1HoldToClose(unittest.TestCase):
    """Paper hold-to-close trial (2026-11-28): no early sells; the trade settles at the round's result."""

    def setUp(self):
        self.an = MagicMock()
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=50.0, auto_start=False)
        self.s.is_enabled = True
        self.s.trend_stake = 1.0
        self.ts = 1795700100 - 1795700100 % 300
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "UP"}

    def test_on_by_default_and_never_sells_early(self):
        self.assertTrue(self.s.trend_hold_to_close)
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        t = self.s.active_trades["BTC"]
        self.assertIn("Hold to the result", t.reason)
        up = rd(self.ts, 0.96, 0.05, up_bid=0.95, down_bid=0.04)          # far above +45%
        self.s._check_dynamic_exits({"BTC": up})
        late = rd(self.ts, 0.10, 0.91, up_bid=0.08, down_bid=0.90)
        late.seconds_remaining = 20                                       # last minute, under 30c
        self.s._check_dynamic_exits({"BTC": late})
        self.assertIn("BTC", self.s.active_trades)                        # still held
        self.assertFalse(getattr(t, "half_sold", False))
        self.assertTrue(self.s.get_state()["trend_hold_to_close"])


class TestTrend1LimitSells(unittest.TestCase):
    """Paper: resting limit sells at the +30% / +45% prices, filled at their price with no fee."""

    def setUp(self):
        self.an = MagicMock()
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=50.0, auto_start=False)
        self.s.is_enabled = True
        self.s.trend_stake = 1.0
        self.s.trend_hold_to_close = False
        self.ts = 1795700100 - 1795700100 % 300
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "UP"}

    def test_on_by_default(self):
        self.assertTrue(self.s.trend_limit_exits)

    def test_orders_fill_at_their_price_with_no_fee(self):
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        t = self.s.active_trades["BTC"]                      # 2 shares, $1 + 3.5c fee
        self.assertAlmostEqual(self.s._limit_price(t, 0.30), 0.67)
        self.assertIn("Limit sells wait", t.reason)
        fees = self.s.total_commissions_paid
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.67, 0.34, up_bid=0.66, down_bid=0.33)})
        self.assertFalse(getattr(t, "half_sold", False))     # bid 66c: the 67c order waits
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.68, 0.33, up_bid=0.67, down_bid=0.32)})
        self.assertTrue(t.half_sold)                         # bid 67c: half filled at 67c
        self.assertAlmostEqual(t.partial_pnl, 0.67 - 0.5125, places=4)
        self.assertAlmostEqual(self.s._limit_price(t, 0.45), 0.74)
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.74, 0.27, up_bid=0.73, down_bid=0.26)})
        self.assertIn("BTC", self.s.active_trades)           # bid 73c: the 74c order waits
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.81, 0.20, up_bid=0.80, down_bid=0.19)})
        self.assertNotIn("BTC", self.s.active_trades)
        done = self.s.trade_history[0]
        self.assertAlmostEqual(done.settlement_price, 0.74)  # filled at the order's price, not the 80c bid
        self.assertAlmostEqual(done.pnl, round(round(0.74 - 0.5125, 2) + (0.67 - 0.5125), 2))
        self.assertAlmostEqual(self.s.total_commissions_paid, fees)   # no sell fees
        self.assertAlmostEqual(self.s.balance, 50.0 + self.s.realized_pnl, places=2)

    def test_a_jump_fills_both_orders_at_once(self):
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        self.s._check_dynamic_exits({"BTC": rd(self.ts, 0.91, 0.10, up_bid=0.90, down_bid=0.09)})
        self.assertNotIn("BTC", self.s.active_trades)
        self.assertAlmostEqual(self.s.trade_history[0].settlement_price, 0.74)

    def test_late_exit_still_sells_at_the_bid(self):
        self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        late = rd(self.ts, 0.21, 0.80, up_bid=0.20, down_bid=0.79)
        late.seconds_remaining = 40
        self.s._check_dynamic_exits({"BTC": late})
        self.assertNotIn("BTC", self.s.active_trades)
        self.assertAlmostEqual(self.s.trade_history[0].settlement_price, 0.20)


class TestTrend1Live(unittest.TestCase):
    """Real-money mode: a $1 fill-or-kill market order (like the website's $1 button), never above 65c."""

    def setUp(self):
        self.an = MagicMock()
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "DOWN"}
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=50.0, auto_start=False)
        self.ex = MagicMock()
        self.ex.is_live_enabled = True
        self.ex.execute_live_market_buy.return_value = {"ok": True, "order_id": "abc", "price": 0.56,
                                                        "shares": 1.7857, "outlay": 1.0}
        self.s.live_executor = self.ex
        self.s.trading_mode = "LIVE"
        self.s.balance = 12.58
        self.s.is_enabled = True
        self.s.trend_live_sell_orders = False               # these tests cover the $1 market-sell version
        self.s.trend_live_stake = 1.0                      # order mechanics tested at $1 (the default is $5)
        self.ts = 1795700100 - 1795700100 % 300

    def live_rd(self, up_ask, down_ask, **kw):
        r = rd(self.ts, up_ask, down_ask, **kw)
        r.clob_token_ids = ["tok_up", "tok_down"]
        return r

    def enter(self):
        self.s.last_analysis = {"coins": {"BTC": self.live_rd(0.45, 0.56)}}
        self.s._trend1_entry({"BTC": self.live_rd(0.45, 0.56)}, self.ts, self.ts + 40)

    def test_spends_one_dollar_on_the_previous_winner(self):
        self.enter()
        kw = self.ex.execute_live_market_buy.call_args.kwargs
        self.assertEqual((kw["token_id"], kw["usdc_amount"], kw["max_price"]), ("tok_down", 1.0, 0.85))
        self.ex.execute_live_5m_order.assert_not_called()   # no 5-share limit orders
        t = self.s.active_trades["BTC"]
        self.assertEqual((t.mode, t.order_id), ("LIVE", "abc"))
        self.assertAlmostEqual(t.cost, 1.0, places=3)
        self.assertTrue(t.reason.startswith("[TREND1 LIVE $1.00]"))

    def test_no_order_above_the_cap_or_when_live_is_off(self):
        self.s._trend1_entry({"BTC": self.live_rd(0.12, 0.89)}, self.ts, self.ts + 40)
        self.ex.execute_live_market_buy.assert_not_called()
        self.ex.is_live_enabled = False
        self.s.rejected_rounds.clear()
        self.s._trend1_entry({"BTC": self.live_rd(0.45, 0.56)}, self.ts, self.ts + 40)
        self.ex.execute_live_market_buy.assert_not_called()

    def test_unfilled_order_is_not_recorded_and_not_retried(self):
        self.ex.execute_live_market_buy.return_value = {"ok": False, "reason": "not filled"}
        self.s._trend1_entry({"BTC": self.live_rd(0.45, 0.56)}, self.ts, self.ts + 40)
        self.s._trend1_entry({"BTC": self.live_rd(0.45, 0.56)}, self.ts, self.ts + 60)
        self.assertEqual(self.s.active_trades, {})
        self.assertEqual(self.ex.execute_live_market_buy.call_count, 1)

    def test_cash_out_is_booked_only_when_the_sale_fills(self):
        self.enter()
        self.ex.execute_live_market_sell.return_value = {"ok": False, "reason": "FOK not filled"}
        out = self.s.cashout_trade("BTC", reason="TREND1_TAKE_PROFIT", exit_price=0.80)
        self.assertFalse(out["ok"])
        self.assertIn("BTC", self.s.active_trades)          # still holding
        self.s._sell_retry_at.clear()
        self.ex.execute_live_market_sell.return_value = {"ok": True, "price": 0.79, "shares": 1.7857, "proceeds": 1.41}
        out = self.s.cashout_trade("BTC", reason="TREND1_TAKE_PROFIT", exit_price=0.80)
        self.assertTrue(out["ok"])
        self.assertNotIn("BTC", self.s.active_trades)
        args = self.ex.execute_live_market_sell.call_args.args
        self.assertEqual(args[0], "tok_down")
        self.assertAlmostEqual(args[2], 0.78)               # never below bid - 2c
        self.ex.execute_live_5m_order.assert_not_called()


class TestTrend1LiveHoldToClose(unittest.TestCase):
    """Real money, user's choice 2026-11-29: $2 buy, no sell order, never sells early, settles at the result."""

    def setUp(self):
        self.an = MagicMock()
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "DOWN"}
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=50.0, auto_start=False)
        self.ex = MagicMock()
        self.ex.is_live_enabled = True
        self.ex.get_account_status.return_value = {"connected": False}
        self.ex.execute_live_market_buy.return_value = {"ok": True, "order_id": "buy1", "price": 0.56,
                                                        "shares": 8.92, "outlay": 5.0}
        self.s.live_executor = self.ex
        self.s.trading_mode = "LIVE"
        self.s.balance = 11.22
        self.s.is_enabled = True
        self.ts = 1795700100 - 1795700100 % 300

    def test_two_dollars_no_sell_order_no_early_sell(self):
        rdc = rd(self.ts, 0.45, 0.56)
        rdc.clob_token_ids = ["tok_up", "tok_down"]
        self.s._trend1_entry({"BTC": rdc}, self.ts, self.ts + 12)
        kw = self.ex.execute_live_market_buy.call_args.kwargs
        self.assertEqual((kw["token_id"], kw["usdc_amount"]), ("tok_down", 2.0))
        t = self.s.active_trades["BTC"]
        self.assertIn("Hold to the result", t.reason)
        self.ex.execute_live_limit_sell.assert_not_called()             # no resting sell order
        late = rd(self.ts, 0.04, 0.97, up_bid=0.03, down_bid=0.96)     # +70%: still held
        late.clob_token_ids = ["tok_up", "tok_down"]
        self.s._check_dynamic_exits({"BTC": late})
        self.assertIn("BTC", self.s.active_trades)
        self.ex.execute_live_market_sell.assert_not_called()


class TestTrend1LiveCashOutButton(TestTrend1LiveHoldToClose):
    """The dashboard's Cash out button in LIVE (user's choice 2026-11-29): sells at the current bid, even at a loss."""

    def enter_then_price(self, up_bid, down_bid):
        rdc = rd(self.ts, 0.45, 0.56)
        rdc.clob_token_ids = ["tok_up", "tok_down"]
        self.s._trend1_entry({"BTC": rdc}, self.ts, self.ts + 12)
        now = rd(self.ts, up_bid + 0.01, down_bid + 0.01, up_bid=up_bid, down_bid=down_bid)
        now.clob_token_ids = ["tok_up", "tok_down"]
        self.s.last_analysis = {"coins": {"BTC": now}}

    def test_losing_trade_sells_at_the_bid(self):
        self.enter_then_price(0.74, 0.25)                       # bought DOWN at 56c, now bid 25c
        self.ex.execute_live_market_sell.return_value = {"ok": True, "price": 0.25, "shares": 8.92, "proceeds": 2.23}
        out = self.s.cashout_trade("BTC")
        self.assertEqual(self.ex.execute_live_market_sell.call_args.args, ("tok_down", 8.92, 0.23))
        self.assertTrue(out["ok"])
        self.assertLess(out["pnl"], 0)
        self.assertNotIn("BTC", self.s.active_trades)

    def test_no_bid_means_no_sale(self):
        self.enter_then_price(0.0, 0.0)
        out = self.s.cashout_trade("BTC")
        self.assertFalse(out["ok"])
        self.ex.execute_live_market_sell.assert_not_called()
        self.assertIn("BTC", self.s.active_trades)


class TestTrend1LiveSellOrder(unittest.TestCase):
    """Real money: after the buy, a real resting SELL order at +40% does the selling (5-share minimum)."""

    def setUp(self):
        self.an = MagicMock()
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "DOWN"}
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=50.0, auto_start=False)
        self.ex = MagicMock()
        self.ex.is_live_enabled = True
        self.ex.get_account_status.return_value = {"connected": False}
        self.ex.execute_live_market_buy.return_value = {"ok": True, "order_id": "buy1", "price": 0.56,
                                                        "shares": 5.30, "outlay": 2.968}
        self.ex.execute_live_limit_sell.return_value = {"ok": True, "order_id": "sell1", "shares": 5.30, "price": 0.80}
        self.ex.get_order_fill.return_value = {"ok": True, "matched": 0.0, "original": 5.30, "status": "live"}
        self.s.live_executor = self.ex
        self.s.trading_mode = "LIVE"
        self.s.balance = 11.22
        self.s.is_enabled = True
        self.s.trend_live_stake = 1.0                      # 5-share minimum tested at $1 (the default is $5)
        self.s.trend_hold_to_close = False                 # these tests cover the +40% resting sell order
        self.ts = 1795700100 - 1795700100 % 300

    def live_rd(self, ts, up_ask, down_ask, **kw):
        r = rd(ts, up_ask, down_ask, **kw)
        r.clob_token_ids = ["tok_up", "tok_down"]
        return r

    def enter(self):
        c = {"BTC": self.live_rd(self.ts, 0.45, 0.56)}
        self.s.last_analysis = {"coins": c}
        self.s._trend1_entry(c, self.ts, self.ts + 40)
        return self.s.active_trades["BTC"]

    def look(self, matched):
        self.ex.get_order_fill.return_value = {"ok": True, "matched": matched, "original": 5.30, "status": "live"}
        self.s._order_check_at.clear()
        self.s._check_dynamic_exits({"BTC": self.live_rd(self.ts, 0.20, 0.81, up_bid=0.19, down_bid=0.80)})

    def test_buys_enough_for_five_shares_and_places_the_order(self):
        t = self.enter()
        kw = self.ex.execute_live_market_buy.call_args.kwargs
        self.assertEqual((kw["token_id"], kw["usdc_amount"]), ("tok_down", 2.97))     # 5.3 shares at 56c
        args = self.ex.execute_live_limit_sell.call_args.args
        self.assertEqual((args[0], args[1]), ("tok_down", 5.30))
        self.assertAlmostEqual(args[2], 0.80)                 # the price that makes +40% after the buy fee
        self.assertEqual((t.sell_order_id, t.sell_order_price), ("sell1", 0.80))
        self.assertIn("Sell order waiting on Polymarket", t.reason)

    def test_the_order_sells_the_bot_never_market_sells(self):
        t = self.enter()
        cost, comm = t.cost, t.commission
        self.look(0.0)
        self.assertIn("BTC", self.s.active_trades)           # bid 80c, order at 81c not filled yet
        self.ex.execute_live_market_sell.assert_not_called()
        self.look(5.30)
        self.assertNotIn("BTC", self.s.active_trades)
        done = self.s.trade_history[0]
        self.assertAlmostEqual(done.pnl, round(5.30 * 0.80 - cost - comm, 2))
        self.assertGreater(done.pnl, 0.35 * cost)
        self.ex.execute_live_market_sell.assert_not_called()

    def test_part_filled_then_round_ends_cancel_and_settle_the_rest(self):
        t = self.enter()
        self.look(2.0)
        self.assertAlmostEqual(t.shares, 3.30)
        part, cost, comm = t.partial_pnl, t.cost, t.commission
        self.ex.get_order_fill.return_value = {"ok": True, "matched": 2.0, "original": 5.30, "status": "canceled"}
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "DOWN", "price_to_beat": 60000.0}
        self.an.feed.get_price.return_value = 59990.0
        self.s._check_settlement({"BTC": self.live_rd(self.ts + 300, 0.5, 0.5)})
        self.ex.cancel_live_order.assert_called_with("sell1")
        done = self.s.trade_history[0]
        self.assertAlmostEqual(done.pnl, round(round(3.30 * 1.0 - cost - comm, 2) + part, 2))   # DOWN won

    def test_too_few_shares_falls_back_to_the_bots_own_sell(self):
        self.s.trend_live_min_shares = 0.0
        self.ex.execute_live_limit_sell.return_value = {"ok": False, "reason": "1.79 shares is under Polymarket's 5-share minimum."}
        self.ex.execute_live_market_buy.return_value = {"ok": True, "order_id": "b", "price": 0.56, "shares": 1.7857, "outlay": 1.0}
        t = self.enter()
        self.assertIsNone(getattr(t, "sell_order_id", None))
        self.assertIn("No sell order", t.reason)


class TestExecutorLimitSell(unittest.TestCase):
    def executor(self):
        import sys
        from unittest import mock
        from polymarket_sentinel.crypto_5m.live_executor import PolymarketLiveExecutor
        ex = PolymarketLiveExecutor.__new__(PolymarketLiveExecutor)
        ex.client = MagicMock()
        ex.is_live_enabled = True
        v2 = MagicMock()
        self.enterContext(mock.patch.dict(sys.modules, {"py_clob_client_v2": v2}))
        return ex, v2

    def test_posts_a_good_till_cancelled_sell(self):
        ex, v2 = self.executor()
        ex.client.create_and_post_order.return_value = {"success": True, "orderID": "s1", "status": "live"}
        res = ex.execute_live_limit_sell("tok", 5.3049, 0.8112)
        self.assertTrue(res["ok"])
        kw = v2.OrderArgsV2.call_args.kwargs
        self.assertEqual((kw["token_id"], kw["size"], kw["price"], kw["side"]), ("tok", 5.30, 0.81, "SELL"))
        self.assertEqual(ex.client.create_and_post_order.call_args.kwargs["order_type"], v2.OrderType.GTC)

    def test_refuses_under_five_shares_and_reads_fills(self):
        ex, _ = self.executor()
        self.assertFalse(ex.execute_live_limit_sell("tok", 4.99, 0.8)["ok"])
        ex.client.create_and_post_order.assert_not_called()
        ex.client.get_order.return_value = {"size_matched": "2.5", "original_size": "5.3", "status": "LIVE"}
        self.assertEqual(ex.get_order_fill("s1"), {"ok": True, "matched": 2.5, "original": 5.3, "status": "live"})


class TestExecutorMarketOrders(unittest.TestCase):
    def executor(self, asks=("0.56",), resp=None):
        import sys
        from unittest import mock
        from polymarket_sentinel.crypto_5m.live_executor import PolymarketLiveExecutor
        ex = PolymarketLiveExecutor.__new__(PolymarketLiveExecutor)
        ex.client = MagicMock()
        ex.client.get_order_book.return_value = {"asks": [{"price": a} for a in asks], "bids": []}
        ex.client.create_and_post_market_order.return_value = resp if resp is not None else {
            "success": True, "status": "matched", "orderID": "o1", "makingAmount": "1.0", "takingAmount": "1.785714"}
        ex.is_live_enabled = True
        v2 = MagicMock()
        self.enterContext(mock.patch.dict(sys.modules, {"py_clob_client_v2": v2}))
        return ex, v2

    def test_buy_spends_dollars_with_a_price_cap(self):
        ex, v2 = self.executor()
        res = ex.execute_live_market_buy("tok", usdc_amount=1.0, max_price=0.65)
        self.assertTrue(res["ok"])
        self.assertAlmostEqual(res["shares"], 1.785714)
        self.assertAlmostEqual(res["price"], 0.56, places=3)
        kw = v2.MarketOrderArgsV2.call_args.kwargs
        self.assertEqual((kw["amount"], kw["side"], kw["price"]), (1.0, "BUY", 0.65))

    def test_buy_aborts_above_cap_and_on_unfilled(self):
        ex, _ = self.executor(asks=("0.70",))
        self.assertFalse(ex.execute_live_market_buy("tok", 1.0, 0.65)["ok"])
        ex.client.create_and_post_market_order.assert_not_called()
        ex, _ = self.executor(resp={"success": True, "status": "unmatched", "orderID": "o2"})
        self.assertFalse(ex.execute_live_market_buy("tok", 1.0, 0.65)["ok"])
        ex, _ = self.executor(resp={"success": False, "errorMsg": "not enough balance"})
        self.assertFalse(ex.execute_live_market_buy("tok", 1.0, 0.65)["ok"])

    def test_sell_reports_what_was_received(self):
        ex, v2 = self.executor(resp={"success": True, "status": "matched", "orderID": "o3",
                                     "makingAmount": "1.785714", "takingAmount": "1.41"})
        res = ex.execute_live_market_sell("tok", 1.785714, 0.78)
        self.assertTrue(res["ok"])
        self.assertAlmostEqual(res["price"], 1.41 / 1.785714, places=4)
        kw = v2.MarketOrderArgsV2.call_args.kwargs
        self.assertEqual((kw["side"], kw["price"]), ("SELL", 0.78))


if __name__ == "__main__":
    unittest.main()


class TestTrend1FlattenReset(unittest.TestCase):
    def test_paper_flatten_and_reset_keeps_it_running(self):
        an = MagicMock()
        s = Btc5mPaperScalper(an, initial_bankroll=200.0, auto_start=False)
        s.is_enabled = True
        s.balance, s.realized_pnl = 161.5, -38.5
        s.day_guard.day_pnl, s.day_guard.loss_hit = -38.5, True
        s.trade_history = [MagicMock()]
        out = s.flatten_and_reset()
        self.assertTrue(out["ok"])
        self.assertTrue(s.is_enabled)
        self.assertEqual((s.balance, s.realized_pnl, s.trade_history), (200.0, 0.0, []))
        self.assertEqual((s.day_guard.day_pnl, s.day_guard.loss_hit), (0.0, False))

    def test_refused_in_live_mode(self):
        s = Btc5mPaperScalper(MagicMock(), initial_bankroll=200.0, auto_start=False)
        s.trading_mode = "LIVE"
        s.balance = 1.98
        out = s.flatten_and_reset()
        self.assertFalse(out["ok"])
        self.assertEqual(s.balance, 1.98)

