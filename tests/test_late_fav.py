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


class TestPriceCap(unittest.TestCase):
    def test_74c_cap_skips_a_78c_favourite_and_buys_a_70c_one(self):
        an = FakeAnalyzer()
        an.set(R, 0.78, 0.23)
        b = LateFavBot(an, auto_start=False, fav_max=0.74, tag="LATE-F74")
        b.tick(R + 185)
        self.assertIsNone(b.active)                           # 78c is above the cap: keep waiting
        an.set(R, 0.70, 0.31)
        b.tick(R + 195)
        self.assertEqual((b.active["side"], b.active["entry"]), ("UP", 0.70))
        self.assertEqual(b.get_state()["rule"]["fav_max"], 0.74)

    def test_controller_has_the_74c_bot_with_the_filter(self):
        from polymarket_sentinel import controller
        src = open(controller.__file__).read()
        self.assertIn('fav_max=0.74, skip_hours=(12, 24), max_speed=5.0', src)
        self.assertIn('"btc_late_f74": self.btc_late_f74.get_state()', src)


class TestEthMornings(unittest.TestCase):
    """ETH-LATE-AM (2026-12-02): the plain late rule on ETH, 00-12 UTC only, no BTC-speed rule, ETH's 0.01 fee."""

    def test_trades_a_morning_round_with_the_eth_fee_and_skips_the_afternoon(self):
        am = R - R % 86400 + 3 * 3600                   # a 03:00 UTC round
        pm = am + 11 * 3600                             # a 14:00 UTC round
        an = FakeAnalyzer()
        an.set(am, 0.72, 0.29)
        an.set(pm, 0.72, 0.29)
        b = LateFavBot(an, auto_start=False, skip_hours=(12, 24), coin="ETH", tag="ETH-LATE-AM")
        b.tick(am + 185)                                # no speed data needed: buys
        self.assertEqual((b.active["side"], b.active["entry"]), ("UP", 0.72))
        n = 10 / 0.72
        self.assertAlmostEqual(b.balance, 200 - 10 - 0.01 * 0.72 * 0.28 * n)
        b.active = None
        b.tick(pm + 185)                                # 14:00 UTC: skipped
        self.assertIsNone(b.active)
        self.assertIn(pm, b.decided_rounds)

    def test_controller_has_the_eth_morning_bot(self):
        from polymarket_sentinel import controller
        src = open(controller.__file__).read()
        self.assertIn('skip_hours=(12, 24), coin="ETH", tag="ETH-LATE-AM"', src)
        self.assertIn('"eth_late_am": self.eth_late_am.get_state()', src)


class FakeFeed:
    def __init__(self):
        self.px = 60000.0

    def is_warm(self, coin):
        return True

    def get_price(self, coin):
        return self.px


def filtered(an, step):
    """A filtered bot whose BTC price moves `step` $ every second for the 5 minutes before the round."""
    an.feed = FakeFeed()
    b = LateFavBot(an, auto_start=False, skip_hours=(12, 24), max_speed=5.0, tag="LATE-F")
    for i in range(300):
        an.feed.px += step if i % 2 else -step
        b.tick(R - 120 + i)
    return b


class OracleFeed(FakeFeed):
    """A feed whose Chainlink stream has one timestamped point a second."""
    def __init__(self, series):
        super().__init__()
        self.series = series

    def get_oracle_series(self, coin, since):
        return [x for x in self.series if x[0] >= since]


class TestSpeedFromChainlink(unittest.TestCase):
    def test_uses_chainlink_timestamps_not_the_bots_own_polls(self):
        an = FakeAnalyzer()
        now = R + 185
        an.feed = OracleFeed([(now - 300 + i, 60000.0 + (2.0 if i % 2 else -2.0)) for i in range(301)])
        b = LateFavBot(an, auto_start=False, max_speed=5.0, tag="LATE-F")
        for i in range(0, 300, 3):                       # the bot itself only polled every 3 s, with big moves
            b._ticks.append((now - 300 + i, 60000.0 + (30.0 if i % 2 else -30.0)))
        self.assertAlmostEqual(b.btc_speed(now), 4.0, places=1)   # +/-$2 alternating each second = $4 moves
        b.last_tick = now
        self.assertEqual(b.get_state()["btc_speed_source"], "chainlink")

    def test_falls_back_to_own_polls_without_chainlink(self):
        an = FakeAnalyzer()
        b = filtered(an, 2.0)                            # FakeFeed has no Chainlink series
        self.assertAlmostEqual(b.btc_speed(R + 180), 2.0, places=1)
        self.assertEqual(b._speed_src, "own polls")


AM = R - R % 86400 + 3 * 3600                # a 03:00 UTC round
PM = AM + 11 * 3600                          # a 14:00 UTC round


class TestLateFavFilter(unittest.TestCase):
    def test_calm_btc_in_the_morning_trades(self):
        an = FakeAnalyzer()
        an.set(AM, 0.72, 0.29)
        b = filtered(an, 2.0)
        self.assertAlmostEqual(b.btc_speed(AM + 180), 2.0, places=1)
        b.tick(AM + 185)
        self.assertEqual(b.active["side"], "UP")
        self.assertEqual(b.active["snapshot"]["btc_speed"], 2.0)

    def test_fast_btc_skips_the_round(self):
        an = FakeAnalyzer()
        an.set(AM, 0.72, 0.29)
        b = filtered(an, 6.0)
        b.tick(AM + 185)
        self.assertIsNone(b.active)
        self.assertIn(AM, b.decided_rounds)

    def test_us_hours_skip(self):
        an = FakeAnalyzer()
        an.feed = FakeFeed()
        an.set(PM, 0.72, 0.29)
        an.set(AM, 0.72, 0.29)
        b = LateFavBot(an, auto_start=False, skip_hours=(12, 24), tag="LATE-F")
        b.tick(AM + 185)                                   # 03:00 UTC round, no speed rule: trades
        self.assertIsNotNone(b.active)
        b.active = None
        b.tick(PM + 185)                                   # 14:00 UTC round: skipped
        self.assertIsNone(b.active)
        self.assertIn(PM, b.decided_rounds)

    def test_no_speed_data_yet_skips(self):
        an = FakeAnalyzer()
        an.set(AM, 0.72, 0.29)
        an.feed = FakeFeed()
        b = LateFavBot(an, auto_start=False, max_speed=5.0)
        b.tick(AM + 185)                                   # just restarted: under 100 s of prices
        self.assertIsNone(b.active)

    def test_resume_time_for_the_countdown(self):
        b = LateFavBot(FakeAnalyzer(), auto_start=False, skip_hours=(12, 24))
        self.assertEqual(b.resume_ts(PM + 185), AM - 3 * 3600 + 86400)      # 14:00 UTC -> next 00:00 UTC
        self.assertIsNone(b.resume_ts(AM + 185))                            # 03:00 UTC: trading, no countdown
        self.assertIsNone(bot(FakeAnalyzer()).resume_ts(PM))                # no hours filter: never

    def test_unfiltered_bot_unchanged(self):
        st = bot(FakeAnalyzer()).get_state()
        self.assertIsNone(st["rule"]["skip_hours"])
        self.assertIsNone(st["rule"]["max_speed"])
        self.assertEqual(st["tag"], "LATE")


class TestLateFavStop(unittest.TestCase):
    def sl(self, an):
        return LateFavBot(an, auto_start=False, stop_bid=0.20, tag="LATE-SL")

    def test_stop_sells_when_the_bid_falls_to_20c(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = self.sl(an)
        b.tick(R + 185)                                       # buy UP at 72c
        shares = 10 / 0.72
        an.set(R, 0.30, 0.72, 0.21, 0.70)
        b.tick(R + 230)                                       # bid 21c: still held
        self.assertIsNotNone(b.active)
        an.set(R, 0.22, 0.80, 0.20, 0.78)
        b.tick(R + 240)                                       # bid 20c: stopped out
        self.assertIsNone(b.active)
        h = b.history[0]
        self.assertEqual((h["status"], h["result"], h["sold_early"]), ("LOST", "stop loss", True))
        expect = shares * 0.20 - fee(shares, 0.20) - 10 - fee(shares, 0.72)
        self.assertAlmostEqual(h["pnl"], round(expect, 2), places=2)
        self.assertAlmostEqual(b.balance, 200 + expect)
        an.set(R, 0.99, 0.02, 0.98, 0.01, winner="UP")       # it came back: no second trade in this round
        b.tick(R + 250)
        b.tick(R + 301)
        self.assertEqual(len(b.history), 1)
        self.assertIsNone(b.active)

    def test_30c_stop_sells_earlier(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = LateFavBot(an, auto_start=False, stop_bid=0.30, tag="LATE-SL30")
        b.tick(R + 185)
        an.set(R, 0.33, 0.70, 0.31, 0.68)
        b.tick(R + 230)                                       # bid 31c: still held
        self.assertIsNotNone(b.active)
        an.set(R, 0.32, 0.70, 0.30, 0.68)
        b.tick(R + 235)                                       # bid 30c: stopped out
        self.assertIsNone(b.active)
        self.assertEqual(b.history[0]["result"], "stop loss")

    def test_filter_and_stop_together(self):
        an = FakeAnalyzer()
        an.set(AM, 0.72, 0.29, 0.71, 0.28)
        an.feed = FakeFeed()
        b = LateFavBot(an, auto_start=False, skip_hours=(12, 24), max_speed=5.0, stop_bid=0.20, tag="LATE-F-SL")
        for i in range(300):                                  # calm BTC before the 03:00 UTC round
            an.feed.px += 2.0 if i % 2 else -2.0
            b.tick(AM - 120 + i)
        b.tick(AM + 185)                                      # filter lets it trade
        self.assertEqual(b.active["side"], "UP")
        an.set(AM, 0.22, 0.80, 0.19, 0.78)
        b.tick(AM + 240)                                      # stop hits
        self.assertEqual(b.history[0]["result"], "stop loss")
        an.set(PM, 0.72, 0.29, 0.71, 0.28)
        b.tick(PM + 185)                                      # US hours: still skipped
        self.assertIsNone(b.active)

    def test_no_stop_holds_the_same_dip(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = bot(an)
        b.tick(R + 185)
        an.set(R, 0.22, 0.80, 0.20, 0.78)
        b.tick(R + 240)
        self.assertIsNotNone(b.active)
        an.set(R, 1.0, 0.0, 0.99, 0.0, winner="UP")
        b.tick(R + 301)
        self.assertEqual(b.history[0]["status"], "WON")

    def test_zero_bid_is_not_a_stop(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = self.sl(an)
        b.tick(R + 185)
        an.set(R, 0.50, 0.55, 0.0, 0.50)                     # empty bid side: no sell for nothing
        b.tick(R + 240)
        self.assertIsNotNone(b.active)
        self.assertEqual(b.get_state()["rule"]["stop_bid"], 0.20)
        self.assertIsNone(bot(FakeAnalyzer()).get_state()["rule"]["stop_bid"])


def candle_bot(an, last):
    """LATE-C with an hour of ordinary $20-body candles, then minute 3 of round R shaped as `last` (o, h, l, c)."""
    b = LateFavBot(an, auto_start=False, candle_filter=True, tag="LATE-C")
    m = R // 60
    for k in range(m - 60, m + 2):
        b._candles[k] = [60000.0, 60030.0, 59990.0, 60020.0]      # body $20, range $40
    b._candles[m + 2] = list(last)
    return b


class TestLateFavCandle(unittest.TestCase):
    def test_normal_candle_trades(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29)
        b = candle_bot(an, (60000, 60030, 59995, 60025))          # body $25 (1.25x), wick 29%
        b.tick(R + 185)
        self.assertEqual(b.active["side"], "UP")
        self.assertEqual(b.active["snapshot"]["candle"]["usual"], 20.0)

    def test_tiny_candle_skips(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29)
        b = candle_bot(an, (60000, 60006, 59996, 60005))          # body $5 (0.25x)
        b.tick(R + 185)
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)

    def test_wicky_candle_skips(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29)
        b = candle_bot(an, (60000, 60060, 59960, 60015))          # body $15 (0.75x) but 85% wick
        b.tick(R + 185)
        self.assertIsNone(b.active)

    def test_no_history_after_restart_skips(self):
        an = FakeAnalyzer()
        an.set(R, 0.72, 0.29)
        b = LateFavBot(an, auto_start=False, candle_filter=True, tag="LATE-C")
        b.tick(R + 185)
        self.assertIsNone(b.active)
        self.assertTrue(b.get_state()["rule"]["candle_filter"])
        self.assertFalse(bot(FakeAnalyzer()).get_state()["rule"]["candle_filter"])

    def test_candles_built_from_prices(self):
        an = FakeAnalyzer()
        an.feed = FakeFeed()
        b = LateFavBot(an, auto_start=False, candle_filter=True)
        t0 = R - R % 60
        for i, p in enumerate((100.0, 105.0, 98.0, 101.0)):
            an.feed.px = p
            b.tick(t0 + i * 10)
        self.assertEqual(b._candles[t0 // 60], [100.0, 105.0, 98.0, 101.0])


class CoinAnalyzer(FakeAnalyzer):
    """Answers only for one coin, so a bot asking for the wrong coin sees no market."""
    def __init__(self, coin):
        super().__init__()
        self.coin, self.asked = coin, set()

    def fetch_polymarket_market(self, coin, round_ts, timeframe="5m"):
        self.asked.add(coin)
        return super().fetch_polymarket_market(coin, round_ts, timeframe) if coin == self.coin else {"found": False}


class TestLateFavCoin(unittest.TestCase):
    def test_eth_bot_trades_eth_rounds(self):
        an = CoinAnalyzer("ETH")
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = LateFavBot(an, auto_start=False, coin="ETH", tag="ETH-LATE")
        b.tick(R + 185)
        self.assertEqual((b.active["side"], b.active["entry"]), ("UP", 0.72))
        an.set(R, 1.0, 0.0, 0.99, 0.0, winner="UP")
        b.tick(R + 301)
        self.assertEqual(b.history[0]["status"], "WON")
        self.assertEqual(an.asked, {"ETH"})

    def test_eth_stop_loss(self):
        an = CoinAnalyzer("ETH")
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = LateFavBot(an, auto_start=False, coin="ETH", stop_bid=0.20, tag="ETH-LATE-SL")
        b.tick(R + 185)
        an.set(R, 0.22, 0.80, 0.20, 0.78)
        b.tick(R + 240)                                       # ETH bid 20c: stopped out
        self.assertIsNone(b.active)
        self.assertEqual(b.history[0]["result"], "stop loss")
        self.assertEqual(an.asked, {"ETH"})

    def test_eth_pays_the_eth_fee_rate(self):
        an = CoinAnalyzer("ETH")
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = LateFavBot(an, auto_start=False, coin="ETH", tag="ETH-LATE")
        b.tick(R + 185)
        shares = 10 / 0.72
        self.assertAlmostEqual(b.active["commission"], shares * 0.01 * 0.72 * 0.28)
        self.assertAlmostEqual(b.balance, 200 - 10 - shares * 0.01 * 0.72 * 0.28)
        an.set(R, 0.22, 0.80, 0.20, 0.78)
        self.assertEqual((b.FEE_RATE, bot(FakeAnalyzer()).FEE_RATE), (0.01, 0.05))
        self.assertEqual(b.get_state()["fee_rate"], 0.01)

    def test_btc_bot_still_asks_for_btc(self):
        an = CoinAnalyzer("ETH")
        an.set(R, 0.72, 0.29, 0.71, 0.28)
        b = bot(an)
        b.tick(R + 185)
        self.assertIsNone(b.active)
        self.assertEqual(an.asked, {"BTC"})

    def test_eth_state_shows_eth_price(self):
        an = FakeAnalyzer()
        an.feed = FakeFeed()
        an.feed.get_price = lambda c: {"ETH": 3000.0}.get(c, 60000.0)
        st = LateFavBot(an, auto_start=False, coin="eth", tag="ETH-LATE").get_state()
        self.assertEqual((st["coin"], st["spot"], st["tag"]), ("ETH", 3000.0, "ETH-LATE"))
        self.assertEqual(bot(FakeAnalyzer()).get_state()["coin"], "BTC")


if __name__ == "__main__":
    unittest.main()
