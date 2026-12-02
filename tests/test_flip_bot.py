import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m.flip_bot import FlipBot
from polymarket_sentinel.crypto_5m.trend_15m import fee

_no_net = patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()


def tearDownModule():
    _no_net.stop()


R = 1795700100 - 1795700100 % 300          # the round we may trade
P = R - 300                                # the round that just ended


class FakeFeed:
    def __init__(self):
        self.twap = {}

    def get_oracle_twap_at(self, coin, ts):
        return self.twap.get(int(ts))


class FakeAnalyzer:
    def __init__(self):
        self.m = {}
        self.feed = FakeFeed()

    def set(self, r, up_ask, down_ask, winner=None):
        self.m[r] = {"found": True, "price_source": "clob", "price_up": up_ask, "price_down": down_ask,
                     "bid_up": 0.0, "bid_down": 0.0, "winning_outcome": winner}

    def fetch_polymarket_market(self, coin, round_ts, timeframe="5m"):
        return self.m.get(round_ts, {"found": False})


def history(an, sizes, winners):
    """Round boundaries so the k-th round before R has size sizes[k-1]; winners[k-1] is its result (k=1 is P)."""
    px = 60000.0
    pts = {R: px}
    for k, s in enumerate(sizes, start=1):
        px -= s if winners[k - 1] == "UP" else -s
        pts[R - 300 * k] = px
    for k, w in enumerate(winners, start=1):
        an.set(R - 300 * k, 1.0, 0.0, winner=w) if w == "UP" else an.set(R - 300 * k, 0.0, 1.0, winner=w)
    return pts


class TestFlip(unittest.TestCase):
    def test_big_move_buys_the_other_side_5_to_15_s_in(self):
        an = FakeAnalyzer()
        b = FlipBot(an, auto_start=False)
        b.bounds = history(an, [40] + [10] * 12, ["UP", "DOWN"] * 7)      # last round 4x the usual, UP
        an.set(R, 0.52, 0.49)
        b.tick(R + 3)                                                       # too early
        self.assertIsNone(b.active)
        b.tick(R + 8)
        self.assertEqual((b.active["side"], b.active["entry"]), ("DOWN", 0.49))
        self.assertEqual(b.active["snapshot"]["size_ratio"], 4.0)
        self.assertAlmostEqual(b.balance, 200 - 10 - fee(10 / 0.49, 0.49, 0.05))

    def test_four_in_a_row_flips_even_before_the_size_test_is_ready(self):
        an = FakeAnalyzer()
        history(an, [10] * 4, ["UP"] * 4)
        b = FlipBot(an, auto_start=False)                                   # no boundaries recorded yet
        an.set(R, 0.50, 0.51)
        b.tick(R + 8)
        self.assertEqual(b.active["side"], "DOWN")
        self.assertEqual(b.active["snapshot"]["streak"], 4)
        self.assertIsNone(b.active["snapshot"]["size_ratio"])

    def test_ordinary_round_is_not_traded(self):
        an = FakeAnalyzer()
        b = FlipBot(an, auto_start=False)
        b.bounds = history(an, [12] + [10] * 12, ["UP", "UP", "DOWN"] + ["UP", "DOWN"] * 6)   # 1.2x, 2 in a row
        an.set(R, 0.50, 0.51)
        b.tick(R + 8)
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)

    def test_flip_side_outside_40_60c_is_skipped(self):
        an = FakeAnalyzer()
        b = FlipBot(an, auto_start=False)
        history(an, [10] * 4, ["DOWN"] * 4)
        an.set(R, 0.65, 0.36)                                               # flip side UP costs 65c
        b.tick(R + 8)
        self.assertIsNone(b.active)
        b.tick(R + 15)
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)

    def test_waits_for_the_last_result_then_settles_with_the_eth_fee(self):
        an = FakeAnalyzer()
        history(an, [10] * 4, ["UP"] * 4)
        an.m[P] = {"found": True, "price_source": "clob", "price_up": 0.5, "price_down": 0.5, "winning_outcome": None}
        b = FlipBot(an, auto_start=False, coin="ETH", tag="ETH-FLIP")
        an.set(R, 0.50, 0.50)
        b.tick(R + 6)                                                       # last result unknown: wait
        self.assertIsNone(b.active)
        self.assertNotIn(R, b.decided_rounds)
        an.set(P, 1.0, 0.0, winner="UP")
        b.tick(R + 9)
        self.assertEqual((b.active["side"], b.active["entry"]), ("DOWN", 0.5))
        an.set(R, 0.0, 1.0, winner="DOWN")
        b.tick(R + 301)
        h = b.history[0]
        self.assertEqual(h["status"], "WON")
        self.assertAlmostEqual(h["pnl"], round(20 - 10 - fee(20, 0.5, 0.01), 2), places=2)

    def test_records_round_boundaries_from_the_oracle(self):
        an = FakeAnalyzer()
        an.feed.twap[R] = 60123.4
        b = FlipBot(an, auto_start=False)
        b.tick(R + 1)                                                       # too soon after the boundary
        self.assertNotIn(R, b.bounds)
        b.tick(R + 2)
        self.assertEqual(b.bounds[R], 60123.4)

    def test_state_and_controller(self):
        b = FlipBot(FakeAnalyzer(), auto_start=False)
        st = b.get_state()
        self.assertTrue(st["rule"]["flip"])
        self.assertEqual((st["rule"]["fav_min"], st["rule"]["fav_max"]), (0.40, 0.60))
        self.assertFalse(st["flip_ready"])
        from polymarket_sentinel import controller
        src = open(controller.__file__).read()
        self.assertIn('"btc_flip": self.btc_flip.get_state()', src)
        self.assertIn('"eth_flip": self.eth_flip.get_state()', src)


if __name__ == "__main__":
    unittest.main()
