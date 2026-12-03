import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m.late_fair_bot import LateFairBot
from polymarket_sentinel.crypto_5m.trend_15m import fee
from tests.test_sure_bot import FakeAnalyzer, R, K

_no_net = patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()


def tearDownModule():
    _no_net.stop()


class TestLateFair(unittest.TestCase):
    def test_buys_the_favourite_when_its_price_is_below_our_chance(self):
        an = FakeAnalyzer()
        an.asks = {"u": 0.72, "d": 0.29}                      # coin $80 above the price to beat: chance ~83%
        b = LateFairBot(an, auto_start=False)
        b.tick(R + 170)                                       # 130 s left: too early
        self.assertIsNone(b.active)
        b.tick(R + 190)                                       # 110 s left
        self.assertEqual((b.active["side"], b.active["entry"], b.active["cost"]), ("UP", 0.72, 17.0))
        self.assertGreater(b.active["snapshot"]["chance"], 0.72)
        self.assertAlmostEqual(b.balance, 400 - 17 - fee(17 / 0.72, 0.72, 0.05))

    def test_skips_the_round_when_the_favourite_is_overpriced(self):
        an = FakeAnalyzer()
        an.feed.level = K + 20                                # coin only $20 above: chance ~59%
        an.asks = {"u": 0.72, "d": 0.29}
        b = LateFairBot(an, auto_start=False)
        b.tick(R + 190)
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)                    # decided once, like the late rule

    def test_waits_for_a_favourite_in_the_60_80c_band(self):
        an = FakeAnalyzer()
        an.asks = {"u": 0.86, "d": 0.15}
        b = LateFairBot(an, auto_start=False)
        b.tick(R + 190)
        self.assertIsNone(b.active)
        self.assertNotIn(R, b.decided_rounds)
        b.tick(R + 211)                                       # 89 s left: window over
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)

    def test_day_stop_at_plus_or_minus_50(self):
        for pnl in (50.5, -51.0):
            an = FakeAnalyzer()
            an.asks = {"u": 0.72, "d": 0.29}
            b = LateFairBot(an, auto_start=False)
            b.history = [{"round_ts": R - 600, "pnl": pnl, "status": "WON" if pnl > 0 else "LOST"}]
            b.tick(R + 190)
            self.assertIsNone(b.active)
            self.assertIn(R, b.decided_rounds)
            self.assertIsNotNone(b.get_state()["day_stop"])
        an = FakeAnalyzer()
        an.asks = {"u": 0.72, "d": 0.29}
        b = LateFairBot(an, auto_start=False)
        b.history = [{"round_ts": R - 86400, "pnl": -80.0, "status": "LOST"}]   # yesterday does not count
        b.tick(R + 190)
        self.assertIsNotNone(b.active)

    def test_state_and_controller(self):
        st = LateFairBot(FakeAnalyzer(), auto_start=False).get_state()
        self.assertTrue(st["rule"]["late_fair"])
        self.assertFalse(st["rule"]["sure"])
        self.assertEqual((st["rule"]["window_start"], st["rule"]["window_end"]), (120, 90))
        self.assertEqual((st["rule"]["fav_min"], st["rule"]["fav_max"]), (0.60, 0.80))
        self.assertEqual(st["stake"], 17.0)
        from polymarket_sentinel import controller
        src = open(controller.__file__).read()
        self.assertIn('"btc_late_fair": self.btc_late_fair.get_state()', src)


if __name__ == "__main__":
    unittest.main()
