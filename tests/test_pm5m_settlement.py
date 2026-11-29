"""5M settlement waits for / is checked against Polymarket's official result (fix 2026-11-28)."""
import unittest
from unittest.mock import MagicMock, patch

from polymarket_sentinel.crypto_5m.day_plan import DayGuard
from polymarket_sentinel.crypto_5m.paper_scalper import Btc5mPaperScalper
from tests.test_poly_trend1 import rd

_no_net = patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()


def tearDownModule():
    _no_net.stop()


class TestSettlement(unittest.TestCase):
    def setUp(self):
        self.an = MagicMock()
        self.an._strike_prices = {}
        self.an.feed.get_price.return_value = 60018.6
        self.s = Btc5mPaperScalper(self.an, initial_bankroll=200.0, auto_start=False)
        self.s.is_enabled = True
        self.ts = 1795828200                                   # 2026-11-28 01:10 UTC: the round booked wrong
        self.an.fetch_polymarket_market.return_value = {"found": True, "winning_outcome": "UP"}   # previous round
        self.s._trend1_entry({"BTC": rd(self.ts, 0.82, 0.19)}, self.ts, self.ts + 11)
        self.t = self.s.active_trades["BTC"]
        self.bal_after_buy = self.s.balance

    def settle(self, market, at=None):
        self.an.fetch_polymarket_market.return_value = market
        nxt = rd(self.ts + 300, 0.5, 0.5)
        nxt.twap_price = 60018.6
        with patch("polymarket_sentinel.crypto_5m.paper_scalper.time.time", return_value=at or self.ts + 302):
            self.s._check_settlement({"BTC": nxt})

    def test_official_result_settles_and_needs_no_check(self):
        self.settle({"found": True, "closed": True, "winning_outcome": "UP",
                     "price_to_beat": 59982.40, "final_price": 60018.97})
        self.assertEqual((self.t.status, self.t.result_basis), ("WON", "official"))
        self.assertEqual(self.s._unverified, [])

    def test_book_result_settles_then_official_confirms(self):
        self.settle({"found": True, "price_up": 0.99, "price_down": 0.02, "price_source": "clob"})
        self.assertEqual((self.t.status, self.t.result_basis, self.t.booked_winner), ("WON", "order book", "UP"))
        self.assertEqual(self.s._unverified, [self.t])
        self.an.fetch_polymarket_market.return_value = {"found": True, "price_to_beat": 59982.40, "final_price": 60018.97}
        self.s._verify_results(now=self.ts + 700)
        self.assertEqual((self.t.status, self.t.result_basis), ("WON", "official"))
        self.assertIn("Confirmed by Polymarket", self.t.reason)
        self.assertEqual(self.s._unverified, [])

    def test_undecided_book_waits_then_uses_own_price(self):
        self.an._strike_prices[f"BTC_{self.ts}"] = 60045.36    # the bot's own (wrong) start price
        self.settle({"found": True, "price_up": 0.5, "price_down": 0.5, "price_source": "clob"})
        self.assertIn("BTC", self.s.active_trades)             # waits for the book to decide
        self.settle({"found": True, "price_up": 0.5, "price_down": 0.5, "price_source": "clob"}, at=self.ts + 300 + 61)
        self.assertNotIn("BTC", self.s.active_trades)
        self.assertEqual((self.t.status, self.t.result_basis), ("LOST", "own price"))
        pnl_lost, real_lost = self.t.pnl, self.s.realized_pnl

        # the official result arrives: UP won -> corrected
        self.an.fetch_polymarket_market.return_value = {"found": True, "price_to_beat": 59982.40, "final_price": 60018.97}
        self.s._verify_results(now=self.ts + 700)
        self.assertEqual(self.t.status, "WON")
        self.assertAlmostEqual(self.t.pnl, round(pnl_lost + round(self.t.shares, 2), 2))
        self.assertAlmostEqual(self.s.realized_pnl, round(real_lost + round(self.t.shares, 2), 2))
        self.assertAlmostEqual(self.s.balance, round(self.bal_after_buy + round(self.t.shares, 2), 2))
        self.assertIn("CORRECTED", self.t.reason)
        self.assertEqual(self.s._unverified, [])

    def test_no_official_result_keeps_checking_then_gives_up(self):
        self.settle({"found": True, "price_up": 0.99, "price_down": 0.02, "price_source": "clob"})
        self.an.fetch_polymarket_market.return_value = {"found": True, "price_up": 0.99}
        self.s._verify_results(now=self.ts + 400)
        self.assertEqual(self.s._unverified, [self.t])
        self.s._verify_results(now=self.ts + 300 + 3601)
        self.assertEqual(self.s._unverified, [])
        self.assertIn("not found within an hour", self.t.reason)

    def test_next_round_exits_ignore_a_trade_waiting_to_settle(self):
        self.s.trend_hold_to_close = False
        self.s._check_dynamic_exits({"BTC": rd(self.ts + 300, 0.02, 0.99, up_bid=0.01, down_bid=0.98)})
        self.assertIn("BTC", self.s.active_trades)             # next round's prices are not this trade's


class TestOfficialWinner(unittest.TestCase):
    def test_rules(self):
        ow = Btc5mPaperScalper._official_winner
        self.assertEqual(ow({"found": True, "price_to_beat": 100.0, "final_price": 100.0}), "UP")   # tie -> Up
        self.assertEqual(ow({"found": True, "price_to_beat": 100.0, "final_price": 99.9}), "DOWN")
        self.assertEqual(ow({"found": True, "closed": True, "winning_outcome": "DOWN"}), "DOWN")
        self.assertIsNone(ow({"found": True, "winning_outcome": "UP"}))              # not closed: not official
        self.assertIsNone(ow({"found": True, "price_to_beat": 100.0}))               # 5m start price alone
        self.assertIsNone(ow(MagicMock()))


class TestDayGuardCorrect(unittest.TestCase):
    def test_correction_fixes_pnl_counts_and_lifts_a_wrong_stop(self):
        import time
        g = DayGuard(300, target=20.0, loss_limit=30.0)
        now = time.time()
        rt = int(now) // 300 * 300
        g.record(-21.0, now, rt)
        g.record(-10.13, now, rt)
        self.assertTrue(g.loss_hit)
        msg = g.correct(-10.13, 2.07, rt)
        self.assertAlmostEqual(g.day_pnl, -18.93)
        self.assertEqual((g.won, g.lost), (1, 1))
        self.assertFalse(g.loss_hit)
        self.assertIn("back to trading", msg)
        self.assertIsNone(g.correct(1.0, 2.0, rt - 86400 * 2))   # an earlier day: ignored


if __name__ == "__main__":
    unittest.main()


class TestDayGuardFile(unittest.TestCase):
    def test_survives_a_restart_same_day_only(self):
        import json, os, tempfile, time
        path = os.path.join(tempfile.mkdtemp(), "state", "dp.json")
        now = time.time()
        rt = int(now) // 300 * 300
        g = DayGuard(300, target=20.0, loss_limit=30.0)
        g.attach(path)
        g.record(-21.0, now, rt)
        g.record(-10.5, now, rt)
        self.assertTrue(g.loss_hit)
        g2 = DayGuard(300, target=20.0, loss_limit=30.0)            # the dashboard restarts
        g2.attach(path)
        self.assertEqual((g2.day_pnl, g2.trades, g2.lost, g2.loss_hit), (-31.5, 2, 2, True))
        self.assertIsNotNone(g2.blocked(now, rt))
        with open(path) as f:
            data = json.load(f)
        data["day"] = "2020-01-01"                                   # yesterday's file is ignored
        with open(path, "w") as f:
            json.dump(data, f)
        g3 = DayGuard(300, target=20.0, loss_limit=30.0)
        g3.attach(path)
        self.assertEqual((g3.day_pnl, g3.trades, g3.loss_hit), (0.0, 0, False))
