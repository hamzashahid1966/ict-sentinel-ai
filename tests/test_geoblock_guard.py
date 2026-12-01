import time
import unittest
from unittest.mock import patch

from polymarket_sentinel.crypto_5m.live_executor import PolymarketLiveExecutor


def executor():
    ex = PolymarketLiveExecutor.__new__(PolymarketLiveExecutor)     # no network, no .env read
    ex.is_live_enabled = False
    ex.client = None
    ex.private_key = None
    ex.funder_address = None
    ex.wallet_address = None
    ex.signature_type = 0
    ex.last_check_status = {}
    return ex


class TestGeoblockGuard(unittest.TestCase):
    def setUp(self):
        self.save = patch.object(PolymarketLiveExecutor, "_save_to_env").start()   # never touch the real .env
        patch.object(PolymarketLiveExecutor, "get_account_status", return_value={"configured": False}).start()

    def tearDown(self):
        patch.stopall()

    def test_live_refused_where_polymarket_blocks_orders(self):
        ex = executor()
        ex._geoblock = {"ok": True, "blocked": True, "country": "US", "region": "OR", "checked_at": time.time()}
        st = ex.set_live_mode(True)
        self.assertFalse(ex.is_live_enabled)
        self.assertIs(st["ok"], False)
        self.assertIn("US-OR", st["reason"])
        self.save.assert_not_called()

    def test_live_allowed_where_orders_are_allowed(self):
        ex = executor()
        ex._geoblock = {"ok": True, "blocked": False, "country": "QA", "region": "DA", "checked_at": time.time()}
        ex.set_live_mode(True)
        self.assertTrue(ex.is_live_enabled)

    def test_switching_off_never_checks(self):
        ex = executor()
        ex.is_live_enabled = True
        with patch.object(PolymarketLiveExecutor, "check_geoblock") as g:
            ex.set_live_mode(False)
        g.assert_not_called()
        self.assertFalse(ex.is_live_enabled)

    def test_check_reads_polymarket_and_drops_the_ip(self):
        ex = executor()
        body = b'{"blocked": false, "ip": "203.0.113.42", "country": "QA", "region": "DA"}'

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return body

        with patch("urllib.request.urlopen", return_value=R()) as u:
            g = ex.check_geoblock()
            ex.check_geoblock()                                       # cached
        self.assertEqual(u.call_count, 1)
        self.assertEqual((g["blocked"], g["country"]), (False, "QA"))
        self.assertNotIn("ip", g)

    def test_failed_check_is_unknown_not_blocked(self):
        ex = executor()
        with patch("urllib.request.urlopen", side_effect=OSError("down")):
            g = ex.check_geoblock()
        self.assertIsNone(g["blocked"])
        self.assertFalse(g["ok"])


if __name__ == "__main__":
    unittest.main()
