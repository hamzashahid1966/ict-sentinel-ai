import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m.late_fav import LateFavBot
from polymarket_sentinel.crypto_5m.trend_15m import fee

_no_net = patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()


def tearDownModule():
    _no_net.stop()


R = 1795700100 - 1795700100 % 300          # a 5-minute round start


class FakeAnalyzer:
    def __init__(self):
        self.m = {}

    def set(self, r, up_ask, down_ask, up_bid=0.0, down_bid=0.0, winner=None):
        self.m[r] = {"found": True, "price_source": "clob", "price_up": up_ask, "price_down": down_ask,
                     "bid_up": up_bid, "bid_down": down_bid, "winning_outcome": winner}

    def fetch_polymarket_market(self, coin, round_ts, timeframe="5m"):
        assert timeframe == "5m"
        return self.m.get(round_ts, {"found": False})


def bot(an):
    return LateFavBot(an, auto_start=False)


class TestLateFav(unittest.TestCase):
    def test_buys_the_favourite_between_120_and_90_s_left_and_holds(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = bot(an)
        b.tick(R + 170)                                       # 130 s left: too early
        self.assertIsNone(b.active)
        b.tick(R + 185)                                       # 115 s left: buy UP at 72c
        self.assertEqual((b.active["side"], b.active["entry"], b.active["cost"]), ("UP", 0.72, 10.0))
        self.assertAlmostEqual(b.balance, 200 - 10 - fee(10 / 0.72, 0.72))
        an.set(R, 0.99, 0.02, 0.98, 0.01)
        b.tick(R + 290)                                       # nearly won: still held, no early sell
        self.assertIsNotNone(b.active)
        an.set(R, 1.0, 0.0, 0.99, 0.0, winner="UP")
        b.tick(R + 301)
        self.assertIsNone(b.active)
        h = b.history[0]
        self.assertEqual(h["status"], "WON")
        self.assertAlmostEqual(h["pnl"], round(10 / 0.72 - 10 - fee(10 / 0.72, 0.72), 2), places=2)

    def test_waits_inside_the_window_for_a_price_in_the_band(self):
        an = FakeAnalyzer()
        an.set(R, 0.85, 0.16)                                 # favourite too expensive
        b = bot(an)
        b.tick(R + 185)
        self.assertIsNone(b.active)
        an.set(R, 0.78, 0.23)                                 # comes into 60-80c, still in the window
        b.tick(R + 200)
        self.assertEqual((b.active["side"], b.active["entry"]), ("UP", 0.78))

    def test_skips_when_no_favourite_in_the_band_and_after_the_window(self):
        an = FakeAnalyzer()
        an.set(R, 0.52, 0.49)                                 # coin flip: no favourite at 60-80c
        b = bot(an)
        for t in range(180, 212, 2):
            b.tick(R + t)
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)
        an.set(R, 0.70, 0.31)
        b.tick(R + 215)                                       # 85 s left: window over
        self.assertIsNone(b.active)

    def test_flatten_and_reset(self):
        an = FakeAnalyzer()
        an.set(R, 0.30, 0.71)
        b = bot(an)
        b.tick(R + 185)
        self.assertEqual(b.active["side"], "DOWN")
        out = b.flatten_and_reset()
        self.assertTrue(out["ok"])
        self.assertIsNone(b.active)
        self.assertEqual((b.balance, b.history), (200.0, []))
        self.assertEqual(b.get_state()["timeframe"], "5m")


if __name__ == "__main__":
    unittest.main()
