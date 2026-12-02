"""
Boot Safety Tests for the Web Command Center.
Verifies that starting the web server never forces the Polymarket 5M scalper
into LIVE real-money mode or arms it without an explicit operator action, and that the
Crypto Sentinel paper bot starts on boot only when CRYPTO_AUTOSTART=1.
"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from polymarket_sentinel.crypto_5m.live_executor import PolymarketLiveExecutor
from polymarket_sentinel.crypto_5m.paper_scalper import Btc5mPaperScalper


class TestWebBootSafety(unittest.TestCase):
    def _make_poly_bot(self):
        executor = PolymarketLiveExecutor()
        scalper = Btc5mPaperScalper(analyzer=MagicMock(), initial_bankroll=50.0, auto_start=False)
        scalper.set_live_executor(executor)
        return SimpleNamespace(btc_scalper=scalper, live_executor=executor)

    def test_boot_leaves_scalper_in_paper_mode_and_unarmed(self):
        """With POLYMARKET_LIVE_ENABLED unset, boot must not switch the scalper to LIVE or arm it."""
        from ict_sentinel.web_server import arm_engines_on_boot

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("POLYMARKET_LIVE_ENABLED", None)
            poly_bot = self._make_poly_bot()
            crypto_bot = MagicMock()

            arm_engines_on_boot(poly_bot=poly_bot, crypto_bot=crypto_bot)

            self.assertEqual(poly_bot.btc_scalper.trading_mode, "PAPER")
            self.assertFalse(poly_bot.btc_scalper.is_enabled)
            crypto_bot.start.assert_not_called()

    def test_crypto_bot_starts_on_boot_only_when_asked(self):
        from ict_sentinel.web_server import arm_engines_on_boot

        with patch.dict(os.environ, {"CRYPTO_AUTOSTART": "1"}):
            os.environ.pop("POLYMARKET_LIVE_ENABLED", None)
            crypto_bot = MagicMock()
            arm_engines_on_boot(poly_bot=self._make_poly_bot(), crypto_bot=crypto_bot)
            crypto_bot.start.assert_called_once()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRYPTO_AUTOSTART", None)
            crypto_bot = MagicMock()
            arm_engines_on_boot(poly_bot=self._make_poly_bot(), crypto_bot=crypto_bot)
            crypto_bot.start.assert_not_called()



class TestPm5mOnlyMode(unittest.TestCase):
    def poly(self, mode="PAPER", live=False):
        s = Btc5mPaperScalper(MagicMock(), initial_bankroll=200.0, auto_start=False)
        s.trading_mode = mode
        return SimpleNamespace(btc_scalper=s, live_executor=SimpleNamespace(is_live_enabled=live))

    def test_arms_the_5m_bot_in_paper(self):
        from ict_sentinel.web_server import arm_5m_paper_bot
        p = self.poly()
        self.assertTrue(arm_5m_paper_bot(p))
        self.assertTrue(p.btc_scalper.is_enabled)

    def test_never_arms_when_live(self):
        from ict_sentinel.web_server import arm_5m_paper_bot
        for p in (self.poly(mode="LIVE"), self.poly(live=True)):
            self.assertFalse(arm_5m_paper_bot(p))
            self.assertFalse(p.btc_scalper.is_enabled)

    def test_5m_stays_off_on_start_unless_asked(self):
        from ict_sentinel.web_server import arm_5m_on_start
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(arm_5m_on_start())
        with patch.dict(os.environ, {"ARM_5M_ON_START": "1"}):
            self.assertTrue(arm_5m_on_start())

    def test_mode_comes_from_the_environment(self):
        from ict_sentinel.web_server import server_only_mode
        with patch.dict(os.environ, {"SENTINEL_ONLY": "PM5M"}):
            self.assertEqual(server_only_mode(), "pm5m")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(server_only_mode(), "")



class TestKeepAwake(unittest.TestCase):
    def test_only_on_render(self):
        from ict_sentinel.web_server import keep_awake_url
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(keep_awake_url())                    # the Mac: never
        with patch.dict(os.environ, {"RENDER_EXTERNAL_URL": "https://x.onrender.com/"}, clear=True):
            self.assertEqual(keep_awake_url(), "https://x.onrender.com/healthz")
        with patch.dict(os.environ, {"RENDER_EXTERNAL_URL": "https://x.onrender.com", "KEEP_AWAKE": "0"}, clear=True):
            self.assertIsNone(keep_awake_url())


if __name__ == "__main__":
    unittest.main()
