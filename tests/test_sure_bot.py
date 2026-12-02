import math
import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m.sure_bot import SureBot, Phi
from polymarket_sentinel.crypto_5m.trend_15m import fee

_no_net = patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()


def tearDownModule():
    _no_net.stop()


R = 1795700100 - 1795700100 % 300
K = 60000.0


class FakeFeed:
    """Chainlink: one point a second alternating +-4.5 around `level` (RMS of 1 s moves = 9, sigma = 10 after
    the bot's /0.9). Binance moved `delta` since the last Chainlink print."""
    def __init__(self):
        self.level, self.delta = K + 80, 0.0

    def get_oracle_series(self, coin, since):
        return [(t, self.level + (4.5 if t % 2 else -4.5)) for t in range(int(since), int(since) + 300)]

    def get_price(self, coin):
        return 1000.0 + self.delta

    def get_price_at(self, coin, ts, max_gap=3.0):
        return 1000.0

    def get_oracle_twap_at(self, coin, ts):
        return None


class FakeAnalyzer:
    def __init__(self):
        self.feed = FakeFeed()
        self.asks = {"u": 0.70, "d": 0.31}
        self.winner = {}

    def fetch_polymarket_market(self, coin, round_ts, timeframe="5m"):
        return {"found": True, "price_source": "clob", "clob_token_ids": ["u", "d"], "price_to_beat": K,
                "price_up": self.asks["u"], "price_down": self.asks["d"], "bid_up": 0.0, "bid_down": 0.0,
                "winning_outcome": self.winner.get(round_ts)}

    def _fetch_clob_book(self, tok):
        return {"bids": [{"price": "0.01", "size": "1"}], "asks": [{"price": str(self.asks[tok]), "size": "1"}]}


def chance(now):
    """What the bot should compute for UP at `now` with the fake feed (last Chainlink point at now - 1)."""
    t_last = int(now - 300) + 299
    cl = K + 80 + (4.5 if t_last % 2 else -4.5)
    return Phi((cl - K) / (10 * math.sqrt(R + 300 - now - 40)))


class TestSure(unittest.TestCase):
    def test_buys_when_the_price_is_10c_below_our_chance(self):
        an = FakeAnalyzer()
        b = SureBot(an, auto_start=False)
        now = R + 200                                         # 100 s left
        self.assertGreater(chance(now), 0.84)                 # ~85%: 70c is 15c below
        b.tick(now)
        self.assertEqual((b.active["side"], b.active["entry"]), ("UP", 0.70))
        self.assertAlmostEqual(b.active["snapshot"]["chance"], round(chance(now), 3), places=3)
        self.assertAlmostEqual(b.balance, 200 - 10 - fee(10 / 0.70, 0.70, 0.05))

    def test_no_buy_when_the_price_is_close_to_our_chance(self):
        an = FakeAnalyzer()
        an.asks = {"u": 0.80, "d": 0.21}
        b = SureBot(an, auto_start=False)
        b.tick(R + 200)
        self.assertIsNone(b.active)
        self.assertNotIn(R, b.decided_rounds)                 # keeps watching the round

    def test_skips_a_side_whose_price_just_fell_5c(self):
        an = FakeAnalyzer()
        an.asks = {"u": 0.78, "d": 0.23}
        b = SureBot(an, auto_start=False)
        b.tick(R + 195)                                       # 78c: not cheap enough yet
        self.assertIsNone(b.active)
        an.asks = {"u": 0.70, "d": 0.31}
        b.tick(R + 200)                                       # fell 8c in 5 s: the market may know - skip
        self.assertIsNone(b.active)
        b.tick(R + 210)                                       # steady at 70c for 10 s: now it buys
        self.assertEqual(b.active["side"], "UP")

    def test_only_trades_from_270_to_60_s_left(self):
        an = FakeAnalyzer()
        b = SureBot(an, auto_start=False)
        b.tick(R + 20)                                        # 280 s left
        self.assertIsNone(b.active)
        b.tick(R + 245)                                       # 55 s left: round over for this bot
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)

    def test_records_the_price_1_and_2_s_later_and_settles_with_the_eth_fee(self):
        an = FakeAnalyzer()
        b = SureBot(an, auto_start=False, coin="ETH", tag="ETH-SURE")
        b.tick(R + 200)
        self.assertEqual(b.active["entry"], 0.70)
        an.asks = {"u": 0.76, "d": 0.25}
        b.tick(R + 201.1)
        an.asks = {"u": 0.79, "d": 0.22}
        b.tick(R + 202.1)
        snap = b.active["snapshot"]
        self.assertEqual((snap["ask_after_1s"], snap["ask_after_2s"]), (0.76, 0.79))
        an.winner[R] = "UP"
        b.tick(R + 301)
        h = b.history[0]
        self.assertEqual(h["status"], "WON")
        self.assertAlmostEqual(h["pnl"], round(10 / 0.70 - 10 - fee(10 / 0.70, 0.70, 0.01), 2), places=2)
        self.assertAlmostEqual(b.get_state()["sure_slip_1s"], 0.06, places=4)

    def test_state_and_controller(self):
        st = SureBot(FakeAnalyzer(), auto_start=False).get_state()
        self.assertTrue(st["rule"]["sure"])
        self.assertEqual((st["rule"]["min_chance"], st["rule"]["margin"]), (0.80, 0.10))
        from polymarket_sentinel import controller
        src = open(controller.__file__).read()
        self.assertIn('"btc_sure": self.btc_sure.get_state()', src)
        self.assertIn('"eth_sure": self.eth_sure.get_state()', src)


if __name__ == "__main__":
    unittest.main()
