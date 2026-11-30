import time
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from polymarket_sentinel.crypto_5m import day_plan
from polymarket_sentinel.crypto_5m.day_plan import DayGuard, market_check, review_trade
from polymarket_sentinel.crypto_5m.models import Btc5mRound
from polymarket_sentinel.crypto_5m.paper_scalper import Btc5mPaperScalper
from polymarket_sentinel.crypto_5m.trend_15m import Trend15mBot

DAY = int(datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc).timestamp())       # 06:00 UTC
R5 = DAY - DAY % 300


def candles(start, closes, open0=60000.0):
    """1-minute candles from `start`, each opening at the previous close."""
    out, o = [], open0
    for i, c in enumerate(closes):
        out.append((start + 60 * i, o, c))
        o = c
    return out


class TestDayGuard(unittest.TestCase):
    def test_stops_for_the_day_at_the_target_and_starts_again_at_00_utc(self):
        g = DayGuard(300, target=20.0)
        g._new_day(DAY)
        self.assertIsNone(g.blocked(DAY, R5))
        g.record(12.0, DAY, R5)
        g.record(-3.0, DAY + 300, R5 + 300)
        self.assertIsNone(g.blocked(DAY + 600, R5 + 600))                # +$9: keep going
        msg = g.record(14.0, DAY + 600, R5 + 600)                         # +$23
        self.assertIn("Target reached", msg)
        self.assertIn("Target reached", g.blocked(DAY + 900, R5 + 900))
        self.assertEqual(g.state(DAY + 900)["status"], "target")
        nxt = int(datetime(2026, 11, 29, 0, 0, 5, tzinfo=timezone.utc).timestamp())   # 03:00 at UTC+3
        self.assertIsNone(g.blocked(nxt, nxt - nxt % 300))
        self.assertEqual((g.day_pnl, g.trades), (0.0, 0))

    def test_loss_stop_at_minus_30_until_the_new_day(self):
        g = DayGuard(300, target=20.0, loss_limit=30.0)
        g._new_day(DAY)
        g.record(-10.0, DAY, R5)
        g.record(5.0, DAY, R5 + 300)
        self.assertIsNone(g.record(-20.0, DAY, R5 + 600))                 # -$25: keep going
        self.assertIsNone(g.blocked(DAY, R5 + 1800))
        msg = g.record(-6.0, DAY, R5 + 1800)                              # -$31
        self.assertIn("Loss stop", msg)
        self.assertIn("Loss stop", g.blocked(DAY, R5 + 2100))
        st = g.state(DAY)
        self.assertEqual((st["status"], st["loss_limit"]), ("loss", 30.0))
        nxt = int(datetime(2026, 11, 29, 0, 0, 5, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(g.blocked(nxt, nxt - nxt % 300))

    def test_no_loss_stop_when_off(self):
        g = DayGuard(300, target=20.0, loss_limit=None)
        g._new_day(DAY)
        g.record(-80.0, DAY, R5)
        self.assertIsNone(g.blocked(DAY, R5 + 300 * 5))

    def test_three_wins_in_a_row_keep_trading_by_default(self):
        g = DayGuard(300, target=100.0)                                   # user's choice 2026-11-29
        g._new_day(DAY)
        for i in range(5):
            self.assertIsNone(g.record(2.0, DAY, R5 + 300 * i))
        self.assertIsNone(g.blocked(DAY, R5 + 300 * 5))
        self.assertFalse(g.need_agree)

    def test_three_wins_in_a_row_watch_three_rounds_then_need_the_market(self):
        g = DayGuard(300, target=100.0, win_cooldown=True)
        g._new_day(DAY)
        for i in range(3):
            msg = g.record(2.0, DAY, R5 + 300 * i)
        self.assertIn("3 wins in a row", msg)
        last = R5 + 600
        for k in (1, 2, 3):
            self.assertIn("Cooling down", g.blocked(DAY, last + 300 * k))
        self.assertIsNone(g.blocked(DAY, last + 1200))                    # 4th round after: allowed...
        self.assertTrue(g.need_agree)                                     # ...only if the market agrees
        self.assertEqual(g.state(DAY, last + 1200)["status"], "waiting")
        g.resumed()
        self.assertEqual(g.state(DAY, last + 1200)["status"], "trading")
        self.assertEqual(g.win_streak, 0)

    def test_three_losses_in_a_row_cool_down_too(self):
        g = DayGuard(900, target=20.0)
        g._new_day(DAY)
        R = DAY - DAY % 900
        g.record(-5.0, DAY, R)
        g.record(1.0, DAY, R + 900)                                       # a win breaks the streak
        for i in range(3):
            msg = g.record(-5.0, DAY, R + 900 * (2 + i))
        self.assertIn("3 losses in a row", msg)
        self.assertIn("Cooling down after 3 losses", g.blocked(DAY, R + 900 * 5))


class TestMarketCheck(unittest.TestCase):
    def test_rising_btc_is_bullish_and_agrees_with_up(self):
        start = R5 - 60 * 60
        cs = candles(start, [60000 + 2 * (i % 2) for i in range(45)] + [60000 + 10 * i for i in range(1, 16)])
        mc = market_check("UP", 15, now=R5 + 10, candles=cs)
        self.assertEqual((mc["trend"], mc["agrees"], mc["against"]), ("Bullish", True, False))
        self.assertEqual(mc["green"], 15)
        self.assertIn("agrees with a UP trade", mc["text"])
        self.assertTrue(market_check("DOWN", 15, now=R5 + 10, candles=cs)["against"])

    def test_flat_btc_is_sideways_and_no_candles_is_unknown(self):
        start = R5 - 60 * 60
        saw = [60000 + 10 * (i % 10) for i in range(45)]          # wobbling hour, then 15 flat minutes
        cs = candles(start, saw + [saw[-1] + 3 * (i % 2) for i in range(15)])
        self.assertEqual(market_check("UP", 15, now=R5 + 10, candles=cs)["trend"], "Sideways")
        mc = market_check("UP", 15, now=R5 + 10, candles=[])
        self.assertEqual((mc["ok"], mc["agrees"]), (False, False))


class TestReview(unittest.TestCase):
    snap = {"shares": 20.0, "cost": 10.0, "commission": 0.17}

    def test_won_held_to_the_result(self):
        cs = candles(R5, [60010, 60020, 60005, 60030, 60040])
        rv = review_trade("UP", R5, 300, "UP", 9.83, self.snap, False, candles=cs)
        self.assertEqual((rv["color"], rv["candles_favor"], rv["candles_against"]), ("green", 4, 1))
        self.assertIn("closed UP (green candle)", rv["text"])
        self.assertIn("held to the result", rv["verdict"][1])

    def test_sold_early_then_round_went_our_way_left_money(self):
        rv = review_trade("UP", R5, 300, "UP", 3.6, self.snap, True, candles=candles(R5, [60010] * 5))
        self.assertAlmostEqual(rv["sell_effect"], 3.6 - 9.83, places=2)
        self.assertIn("left $6.23 on the table", rv["verdict"][1])

    def test_sold_early_then_round_went_against_us_saved_money(self):
        mc = {"ok": True, "trend": "Bearish", "against": True, "agrees": False}
        rv = review_trade("UP", R5, 300, "DOWN", 2.0, self.snap, True, mc,
                          candles=candles(R5, [59990, 59980, 59970, 59990, 59960]))
        self.assertEqual(rv["color"], "red")
        self.assertIn("saved $12.17", rv["verdict"][1])
        self.assertIn("against us inside the round (4 of 5", rv["verdict"][2])
        self.assertIn("Bearish: against this trade", rv["verdict"][3])


def rd(round_ts, up_ask, down_ask, up_bid=0.0, down_bid=0.0):
    return Btc5mRound(price_source="clob", round_id=f"btc-updown-5m-{round_ts}", slug="m", title="BTC",
                      strike_price=60000.0, current_btc_price=60000.0, price_delta=0.0, start_time=round_ts,
                      end_time=round_ts + 300, seconds_remaining=200, market_price_up=up_ask, market_price_down=down_ask,
                      calculated_prob_up=0.5, calculated_prob_down=0.5, z_score=0.0, ict_fvg_status="NEUTRAL",
                      signal="ABSTAIN", signal_reason="", symbol="BTC", bid_up=up_bid, bid_down=down_bid)


BULL = {"ok": True, "trend": "Bullish", "agrees": True, "against": False, "text": "BTC Bullish."}
BEAR = {"ok": True, "trend": "Bearish", "agrees": False, "against": True, "text": "BTC Bearish."}


class TestFiveMinuteBotDayPlan(unittest.TestCase):
    def setUp(self):
        self.an = MagicMock()
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "UP"}
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=200.0, auto_start=False)
        self.s.is_enabled = True
        self.now = int(time.time())
        self.ts = self.now - self.now % 300

    def test_entry_records_the_market_check_and_snapshot(self):
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.market_check", return_value=BULL):
            self.s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 12)
        t = self.s.active_trades["BTC"]
        self.assertEqual(t.market_check["trend"], "Bullish")
        self.assertAlmostEqual(t.entry_snapshot["cost"], t.cost)
        self.assertEqual(self.s.get_state()["active_trade"]["market_check"]["trend"], "Bullish")

    def test_no_trade_after_the_day_target(self):
        self.s.day_guard.record(25.0, self.now, self.ts - 300)
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.market_check", return_value=BULL):
            self.s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 12)
        self.assertEqual(self.s.active_trades, {})
        self.assertEqual(self.s.get_state()["day_plan"]["status"], "target")

    def test_no_trade_after_the_30_dollar_loss_stop(self):
        self.assertEqual(self.s.day_guard.loss_limit, 30.0)
        self.s.day_guard.record(-31.0, self.now, self.ts - 300)
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.market_check", return_value=BULL):
            self.s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 12)
        self.assertEqual(self.s.active_trades, {})
        self.assertEqual(self.s.get_state()["day_plan"]["status"], "loss")

    def test_after_a_cool_down_it_waits_for_the_market_to_agree(self):
        g = self.s.day_guard
        g.need_agree = True                                   # cool-down rounds are over
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.market_check", return_value=BEAR):
            self.s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 12)
        self.assertEqual(self.s.active_trades, {})            # UP while BTC is bearish: wait
        self.s.rejected_rounds.clear()
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.market_check", return_value=BULL):
            self.s._trend1_entry({"BTC": rd(self.ts, 0.55, 0.46)}, self.ts, self.ts + 12)
        self.assertIn("BTC", self.s.active_trades)
        self.assertFalse(g.need_agree)

    def test_closed_trade_counts_for_the_day_and_gets_reviewed_after_the_round(self):
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.market_check", return_value=BULL):
            self.s._trend1_entry({"BTC": rd(self.ts, 0.50, 0.51)}, self.ts, self.ts + 12)
        self.s.cashout_trade("BTC", reason="TREND1_LIMIT_SELL", exit_price=0.70, maker=True)
        t = self.s.trade_history[0]
        self.assertTrue(t.closed_early)
        self.assertEqual(self.s.day_guard.trades, 1)
        self.assertAlmostEqual(self.s.day_guard.day_pnl, t.pnl, places=2)
        self.s._run_reviews(now=self.ts + 100)                # round still open: no review yet
        self.assertIsNone(t.review)
        with patch.object(day_plan, "fetch_candles", return_value=candles(self.ts, [60010] * 5)):
            self.s._run_reviews(now=self.ts + 330)
        self.assertEqual(t.review["result"], "UP")
        self.assertIn("closed UP", t.review["text"])
        h = self.s.get_state()["history"][0]
        self.assertEqual((h["review"]["color"], h["market_check"]["trend"]), ("green", "Bullish"))


class FakeAnalyzer15:
    def __init__(self):
        self.m = {}

    def set(self, r, up_ask, down_ask, up_bid=0.0, down_bid=0.0, winner=None):
        self.m[r] = {"found": True, "price_source": "clob", "price_up": up_ask, "price_down": down_ask,
                     "bid_up": up_bid, "bid_down": down_bid, "winning_outcome": winner}

    def fetch_polymarket_market(self, coin, round_ts, timeframe="5m"):
        return self.m.get(round_ts, {"found": False})


class TestFifteenMinuteBotDayPlan(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.R = int(self.now) - int(self.now) % 900
        self.an = FakeAnalyzer15()
        self.an.set(self.R - 900, 0.99, 0.01, winner="UP")
        self.an.set(self.R, 0.55, 0.46, 0.54, 0.45)
        self.b = Trend15mBot(self.an, stake=20.0, bankroll=400.0, day_target=20.0, day_loss_limit=30.0,
                             auto_start=False)

    def test_loss_stop_blocks_the_15m_bot(self):
        self.b.day_guard.record(-40.0, self.now, self.R - 900)
        with patch("polymarket_sentinel.crypto_5m.trend_15m.market_check", return_value=BULL):
            self.b._maybe_enter(self.R + 11)
        self.assertIsNone(self.b.active)
        self.assertEqual(self.b.get_state()["day_plan"]["status"], "loss")

    def test_trade_records_why_and_market_and_target_stops_trading(self):
        with patch("polymarket_sentinel.crypto_5m.trend_15m.market_check", return_value=BULL):
            self.b._maybe_enter(self.R + 11)
        self.assertEqual(self.b.active["market"]["trend"], "Bullish")
        self.assertIn("won by UP", self.b.active["why"])
        self.b.active = None
        self.b.decided_rounds.clear()
        self.b.day_guard.record(30.0, self.now, self.R - 900)
        with patch("polymarket_sentinel.crypto_5m.trend_15m.market_check", return_value=BULL):
            self.b._maybe_enter(self.R + 11)
        self.assertIsNone(self.b.active)
        self.assertEqual(self.b.get_state()["day_plan"]["status"], "target")

    def test_close_books_the_day_and_review_fills_in(self):
        with patch("polymarket_sentinel.crypto_5m.trend_15m.market_check", return_value=BULL):
            self.b._maybe_enter(self.R + 11)
        self.an.set(self.R, 0.99, 0.01, 0.98, 0.01, winner="UP")
        self.b._manage(self.R + 905)
        h = self.b.history[0]
        self.assertEqual(self.b.day_guard.trades, 1)
        with patch.object(day_plan, "fetch_candles", return_value=candles(self.R, [60010] * 15)):
            self.b._run_reviews(self.R + 930)
        self.assertEqual((h["review"]["result"], h["review"]["candles_favor"]), ("UP", 1))
        self.assertIn("held to the result", h["review"]["verdict"][1])

    def test_spot_uses_chainlink_like_polymarket(self):
        feed = MagicMock()
        feed.get_oracle_analysis.return_value = {"spot": 59760.0, "source": "chainlink"}
        feed.get_price.return_value = 59815.0                 # Binance BTCUSDT (Tether), ~$55 higher
        self.an.feed = feed
        st = self.b.get_state()
        self.assertEqual((st["spot"], st["spot_source"]), (59760.0, "chainlink"))


if __name__ == "__main__":
    unittest.main()


class TestDayGuardFromReset(unittest.TestCase):
    """The bots count from the last reset, not per UTC day (user's choice 2026-11-30)."""

    def test_no_rollover_at_midnight(self):
        g = DayGuard(300, target=25.0, loss_limit=30.0, per_day=False)
        g._new_day(DAY)
        g.record(-7.77, DAY, R5)                                          # yesterday afternoon
        g.blocked(DAY + 86400, R5 + 86400)                                # next day: still the same plan
        self.assertEqual(g.day_pnl, -7.77)
        msg = None
        for i in range(4):
            msg = g.record(8.0, DAY + 86400, R5 + 86400 + 300 * i) or msg
        self.assertFalse(g.target_hit)                                    # +24.23 since reset: not yet
        msg = g.record(1.0, DAY + 86400, R5 + 86400 + 1500)
        self.assertTrue(g.target_hit)
        self.assertIn("until you press Flatten & Reset", msg)
        self.assertEqual(g.state(DAY + 86400)["per_day"], False)

    def test_saved_plan_loads_on_a_later_day(self):
        import json, os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "plan.json")
        json.dump({"day": "2000-01-01", "day_pnl": -12.5, "trades": 3, "won": 1, "lost": 2}, open(path, "w"))
        g = DayGuard(300, target=25.0, per_day=False)
        g.attach(path)
        self.assertEqual((g.day_pnl, g.trades), (-12.5, 3))

