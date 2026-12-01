import time
import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m.round_analyzer import BtcRoundAnalyzer

R = 1796121900                                       # Dec 1 2026 10:45 UTC: the round the old guess got wrong


class Feed:
    """Our exchange feed: Binance-like prices that sit ~$65 above Polymarket's Chainlink line."""
    def __init__(self, ticks):
        self.ticks = ticks                           # {unix second: price}

    def get_price_at(self, coin, ts, max_gap=3.0):
        near = [t for t in self.ticks if abs(t - ts) <= max_gap]
        return self.ticks[min(near, key=lambda t: abs(t - ts))] if near else None


def analyzer(ticks):
    return BtcRoundAnalyzer(Feed(ticks))


class TestStrikeLock(unittest.TestCase):
    def test_uses_our_price_at_the_exact_open_second(self):
        an = analyzer({R: 61264.05, R + 1: 61279.95})
        self.assertEqual(an.lock_strike("BTC", R, 61222.78, fallback_px=61240.0), 61264.05)
        self.assertEqual(an._strike_sources[f"BTC_{R}"], "open")

    def test_open_price_replaces_an_earlier_guess(self):
        an = analyzer({})
        self.assertEqual(an.lock_strike("BTC", R, None, fallback_px=61271.08), 61271.08)   # no tick yet: guess
        an.feed.ticks = {R: 61264.05}
        self.assertEqual(an.lock_strike("BTC", R, None, fallback_px=61300.0), 61264.05)    # better source wins

    def test_a_guess_never_replaces_the_open_price(self):
        an = analyzer({R: 61264.05})
        an.lock_strike("BTC", R, None, fallback_px=0)
        an.feed.ticks = {}
        self.assertEqual(an.lock_strike("BTC", R, None, fallback_px=61300.0), 61264.05)

    def test_joined_late_uses_polymarket_line_plus_the_feed_gap(self):
        an = analyzer({R: 61264.05})
        an.lock_strike("BTC", R, 61200.0, fallback_px=0)                                  # gap measured: +64.05
        an.feed.ticks = {}                                                                # next round: no open tick
        self.assertAlmostEqual(an.lock_strike("BTC", R + 300, 61250.0, fallback_px=61400.0), 61314.05)
        self.assertEqual(an._strike_sources[f"BTC_{R + 300}"], "polymarket+gap")

    def test_stale_gap_is_not_used(self):
        an = analyzer({})
        an._feed_gap["BTC"] = (64.0, time.time() - 3600)
        self.assertEqual(an.lock_strike("BTC", R, 61200.0, fallback_px=61250.0), 61250.0)
        self.assertEqual(an._strike_sources[f"BTC_{R}"], "guess")


class TestLivePriceToBeat(unittest.TestCase):
    def test_reads_open_price_and_caches_it(self):
        an = analyzer({})
        with patch.object(an, "_http_json", return_value={"openPrice": 61222.77586, "closePrice": None}) as h:
            self.assertAlmostEqual(an.fetch_live_price_to_beat("btc", R), 61222.77586)
            self.assertAlmostEqual(an.fetch_live_price_to_beat("BTC", R), 61222.77586)
        self.assertEqual(h.call_count, 1)
        url = h.call_args[0][0]
        self.assertIn("symbol=BTC", url)
        self.assertIn("eventStartTime=2026-12-01T10:45:00Z", url)
        self.assertIn("variant=fiveminute", url)
        self.assertIn("endDate=2026-12-01T10:50:00Z", url)

    def test_failure_returns_none_and_retries_later(self):
        an = analyzer({})
        with patch.object(an, "_http_json", side_effect=OSError("down")) as h:
            self.assertIsNone(an.fetch_live_price_to_beat("BTC", R))
            self.assertIsNone(an.fetch_live_price_to_beat("BTC", R))                     # cached for 15 s
        self.assertEqual(h.call_count, 1)
        an._live_ptb[f"BTC_{R}"] = (None, time.time() - 20)
        with patch.object(an, "_http_json", return_value={"openPrice": 61222.78}):
            self.assertAlmostEqual(an.fetch_live_price_to_beat("BTC", R), 61222.78)


if __name__ == "__main__":
    unittest.main()
