import json
import time
import unittest
from unittest.mock import MagicMock

from polymarket_sentinel.crypto_5m.chainlink_feed import (ChainlinkOracleFeed, TOPIC_SPOT, TOPIC_TWAP,
                                                          parse_polybolt_frame)
from polymarket_sentinel.crypto_5m.round_analyzer import BtcRoundAnalyzer

R = 1796124900                                        # Dec 1 2026 11:35 UTC: Chainlink matched the line to the cent


def feed():
    return ChainlinkOracleFeed(start=False, creds_provider=None)


class TestParsePolyBolt(unittest.TestCase):
    def test_live_update(self):
        msg = json.dumps({"v": 1, "channel": "price.crypto", "seq": 2, "ts": 1796124900000,
                          "payload": {"symbol": "btcusd", "value": 61247.739, "timestamp": 1796124900000,
                                      "source": "chainlink"}})
        self.assertEqual(parse_polybolt_frame(msg), [(TOPIC_SPOT, "BTC", 1796124900.0, 61247.739, "chainlink")])

    def test_snapshot_and_twap(self):
        msg = json.dumps({"v": 1, "channel": "price.crypto.twap", "snapshot": True,
                          "payload": {"symbol": "ethusd", "source": "chainlink",
                                      "data": [{"timestamp": 1796124899000, "value": 1710.1},
                                               {"timestamp": 1796124900000, "value": 1710.2}]}})
        out = parse_polybolt_frame(msg)
        self.assertEqual([o[:2] for o in out], [(TOPIC_TWAP, "ETH"), (TOPIC_TWAP, "ETH")])
        self.assertEqual(out[1][3], 1710.2)

    def test_acks_errors_and_unknown_symbols_give_nothing(self):
        for m in ({"op": "authed", "rid": "a1"}, {"op": "error", "code": "chainlink_key_required"},
                  {"channel": "price.crypto", "payload": {"symbol": "dogeusd", "value": 1, "timestamp": 1}}):
            self.assertEqual(parse_polybolt_frame(json.dumps(m)), [])
        self.assertEqual(parse_polybolt_frame("not json"), [])


class TestFeedReaders(unittest.TestCase):
    def test_spot_source_follows_the_points(self):
        f = feed()
        now = time.time()
        f.ingest([(TOPIC_SPOT, "BTC", now, 61248.4, "pyth")])
        self.assertEqual(f.spot_source("BTC"), "pyth")
        f.ingest([(TOPIC_SPOT, "BTC", now + 1, 61247.7, "chainlink")])
        self.assertEqual(f.spot_source("BTC"), "chainlink")

    def test_own_60s_average_when_no_server_twap(self):
        f = feed()
        now = time.time()
        f.ingest([(TOPIC_SPOT, "BTC", now - 90, 100.0, "pyth"), (TOPIC_SPOT, "BTC", now - 30, 200.0, "pyth"),
                  (TOPIC_SPOT, "BTC", now, 300.0, "pyth")])
        v, age = f.get_twap("BTC")
        self.assertAlmostEqual(v, 250.0)                # the point 90 s ago is outside the 60 s window
        self.assertLess(age, 5)

    def test_server_twap_preferred_when_fresh(self):
        f = feed()
        now = time.time()
        f.ingest([(TOPIC_SPOT, "BTC", now, 300.0, "chainlink"), (TOPIC_TWAP, "BTC", now, 280.0)])
        self.assertEqual(f.get_twap("BTC")[0], 280.0)

    def test_spot_at_a_second(self):
        f = feed()
        f.ingest([(TOPIC_SPOT, "BTC", R - 1, 61240.0, "chainlink"), (TOPIC_SPOT, "BTC", R, 61247.739, "chainlink")])
        self.assertEqual(f.get_spot_at("BTC", R), 61247.739)
        self.assertIsNone(f.get_spot_at("BTC", R + 60))

    def test_no_credentials_means_no_polybolt(self):
        self.assertEqual(feed().mode, "rtds")


class TestCredsFromEnv(unittest.TestCase):
    def test_data_wallet_keys_preferred_over_the_wallet_key(self):
        from unittest.mock import patch
        from polymarket_sentinel.crypto_5m.chainlink_feed import polybolt_creds_from_env
        env = {"POLYBOLT_API_KEY": "k", "POLYBOLT_API_SECRET": "s", "POLYBOLT_API_PASSPHRASE": "p",
               "POLYMARKET_PRIVATE_KEY": "0xshould-not-be-used"}
        with patch.dict("os.environ", env, clear=True):
            self.assertEqual(polybolt_creds_from_env(), {"apiKey": "k", "secret": "s", "passphrase": "p"})

    def test_needs_all_three_keys(self):
        from unittest.mock import patch
        from polymarket_sentinel.crypto_5m.chainlink_feed import polybolt_creds_from_env
        with patch.dict("os.environ", {"POLYBOLT_API_KEY": "k", "POLYBOLT_API_SECRET": "s"}, clear=True):
            self.assertIsNone(polybolt_creds_from_env())             # no passphrase, no wallet key: none


class TestClobApiCreds(unittest.TestCase):
    def test_works_with_both_library_versions(self):
        from polymarket_sentinel.crypto_5m.chainlink_feed import clob_api_creds

        class V1:                                       # py-clob-client: create_or_derive_api_creds
            def create_or_derive_api_creds(self): return "v1"

        class V2:                                       # py-clob-client-v2: create_or_derive_api_key
            def create_or_derive_api_key(self): return "v2"

        class Old:                                      # neither: derive, else create
            def derive_api_key(self): raise RuntimeError("no key yet")
            def create_api_key(self): return "created"

        self.assertEqual([clob_api_creds(c()) for c in (V1, V2, Old)], ["v1", "v2", "created"])


class TestOracleSeriesStrike(unittest.TestCase):
    def analyzer(self, oracle_at_open=None, exchange_at_open=61312.85):
        f = MagicMock()
        f.get_oracle_price_at.return_value = oracle_at_open
        f.get_price_at.return_value = exchange_at_open
        return BtcRoundAnalyzer(f)

    def test_chainlink_series_uses_polymarkets_line(self):
        an = self.analyzer()
        self.assertEqual(an.lock_strike("BTC", R, 61247.739, fallback_px=0, series="chainlink"), 61247.739)
        self.assertEqual(an._strike_sources[an.strike_key("BTC", R, "chainlink")], "polymarket")

    def test_oracle_price_at_open_until_the_line_is_known(self):
        an = self.analyzer(oracle_at_open=61247.5)
        self.assertEqual(an.lock_strike("BTC", R, None, fallback_px=61300, series="chainlink"), 61247.5)
        self.assertEqual(an.lock_strike("BTC", R, 61247.739, fallback_px=61300, series="chainlink"), 61247.739)

    def test_series_never_mix(self):
        an = self.analyzer(oracle_at_open=61247.5)
        ex = an.lock_strike("BTC", R, 61247.739, fallback_px=0, series="binance")
        cl = an.lock_strike("BTC", R, 61247.739, fallback_px=0, series="chainlink")
        self.assertEqual((ex, cl), (61312.85, 61247.739))   # $65 apart: each compared only with its own series


R2 = 1796129700                                       # Dec 1 12:55 UTC: page line $61,241.48 = Chainlink TWAP at the open


class TestTwapLine(unittest.TestCase):
    def test_twap_at_the_open_second(self):
        f = feed()
        f.ingest([(TOPIC_TWAP, "BTC", R2 - 1, 61241.4816792576), (TOPIC_TWAP, "BTC", R2, 61241.4816792576),
                  (TOPIC_TWAP, "BTC", R2 + 1, 61241.0585631572), (TOPIC_SPOT, "BTC", R2, 61232.7816423575, "chainlink")])
        self.assertAlmostEqual(f.get_twap_at("BTC", R2), 61241.4816792576)

    def test_own_average_when_no_server_twap(self):
        f = feed()
        f.ingest([(TOPIC_SPOT, "BTC", R2 - 60 + i, 100.0 + i, "pyth") for i in range(61)])
        self.assertAlmostEqual(f.get_twap_at("BTC", R2), 130.0)
        self.assertIsNone(feed().get_twap_at("BTC", R2))

    def test_twap_line_beats_the_spot_open_and_gamma_beats_both(self):
        f = MagicMock()
        f.get_oracle_price_at.return_value = None
        an = BtcRoundAnalyzer(f)
        spot = an.lock_strike("BTC", R2, 61232.78, 0, series="chainlink", official_kind="spot-open")
        twap = an.lock_strike("BTC", R2, 61241.48, 0, series="chainlink", official_kind="twap-open")
        gamma = an.lock_strike("BTC", R2, 61241.50, 0, series="chainlink", official_kind="gamma")
        again = an.lock_strike("BTC", R2, 61232.78, 0, series="chainlink", official_kind="spot-open")
        self.assertEqual((spot, twap, gamma, again), (61232.78, 61241.48, 61241.50, 61241.50))


class TestOracleAnalysisSource(unittest.TestCase):
    def test_reports_pyth_when_polybolt_serves_pyth(self):
        from polymarket_sentinel.crypto_5m.price_feed import MultiCryptoPriceFeed
        pf = MultiCryptoPriceFeed(start_background=False, use_chainlink=False)
        cl = MagicMock()
        cl.get_spot.return_value = (61248.4, 0.5)
        cl.get_twap.return_value = (61250.0, 0.5)
        cl.spot_source.return_value = "pyth"
        pf.chainlink = cl
        o = pf.get_oracle_analysis("BTC")
        self.assertEqual((o["source"], o["spot"]), ("pyth", 61248.4))


if __name__ == "__main__":
    unittest.main()
