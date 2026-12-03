import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m import volume_probe
from polymarket_sentinel.crypto_5m.late_fav import LateFavBot
from polymarket_sentinel.crypto_5m.sure_bot import SureBot
from tests.test_late_fav import FakeAnalyzer as LateAnalyzer, R as LR
from tests.test_sure_bot import FakeAnalyzer as SureAnalyzer, R as SR

_no_net = patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()


def tearDownModule():
    _no_net.stop()


T = 1795700100 - 1795700100 % 300 + 200       # a moment 200 s into a round


def rows(last=100.0, usual=50.0):
    """70 minutes of 1-minute volumes: `usual` each, then `last` in the last full minute before T."""
    m_last = T // 60 * 60 - 60
    out = [(m_last - 60 * i, usual) for i in range(69, 0, -1)]
    return out + [(m_last, last), (m_last + 60, 1.0)]       # the running minute is ignored


class TestVolumeInfo(unittest.TestCase):
    def test_ratio_group_and_rise(self):
        with patch.object(volume_probe, "_klines", return_value=rows(last=200.0)):
            v = volume_probe.volume_info("BTC", T)
        self.assertEqual((v["vr"], v["group"], v["rise"]), (4.0, "very high", True))
        with patch.object(volume_probe, "_klines", return_value=rows(last=30.0)):
            v = volume_probe.volume_info("BTC", T)
        self.assertEqual((v["vr"], v["group"], v["rise"]), (0.6, "low", False))

    def test_previous_round_ratio(self):
        r = T - 200
        data = rows()
        data = [(t, 150.0 if r - 300 <= t < r else v) for t, v in data]   # the round that just ended: 3x volume
        with patch.object(volume_probe, "_klines", return_value=data):
            v = volume_probe.volume_info("ETH", T, round_ts=r)
        self.assertEqual(v["prev_round_vr"], 3.0)

    def test_no_data_gives_none(self):
        with patch.object(volume_probe, "_klines", return_value=None):
            self.assertIsNone(volume_probe.volume_info("BTC", T))


def sync_record(snapshot, coin, ts, round_ts=None):
    snapshot["volume"] = {"vr": 1.2, "group": "normal", "coin": coin}


class TestBotsRecordVolume(unittest.TestCase):
    def test_late_bot_records_only_when_started_by_the_server(self):
        an = LateAnalyzer()
        an.set(LR, 0.72, 0.29)
        with patch.object(volume_probe, "record_async", side_effect=sync_record) as rec:
            b = LateFavBot(an, auto_start=False)
            b.tick(LR + 185)
            self.assertNotIn("volume", b.active["snapshot"])         # tests and scripts: no network call
            rec.assert_not_called()
            b2 = LateFavBot(an, auto_start=False, coin="ETH")
            b2.record_volume = True                                   # what start() sets on the server
            b2.tick(LR + 185)
        self.assertEqual(b2.active["snapshot"]["volume"]["coin"], "ETH")

    def test_sure_bot_records_volume(self):
        an = SureAnalyzer()
        b = SureBot(an, auto_start=False)
        b.record_volume = True
        with patch.object(volume_probe, "record_async", side_effect=sync_record):
            b.tick(SR + 200)
        self.assertEqual(b.active["snapshot"]["volume"]["group"], "normal")


if __name__ == "__main__":
    unittest.main()
