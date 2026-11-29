"""
Crypto Sentinel V2 research tests: Engine A debug fixtures, the V2_RESEARCH profile's position cap
and 30/70 Target 1 split. Synthetic candles only; no network, no real database.
"""

import unittest
from typing import List

from crypto_sentinel.config import STRATEGY_PROFILES, profile_t1_fraction, profile_max_positions
from crypto_sentinel.models import CryptoCandle, AnalysisOpportunity, CryptoPosition
from crypto_sentinel.engines.ict_engine import ICTLiquidityEngine, ICTLiquidityEngineV1
from crypto_sentinel.risk_engine import CryptoRiskEngine
from crypto_sentinel.storage import CryptoStorageEngine
from crypto_sentinel.order_manager import CryptoOrderManager


def _c(i: int, o: float, h: float, l: float, c: float, v: float = 500.0, tf: int = 300) -> CryptoCandle:
    return CryptoCandle(1_700_000_000 + i * tf, o, h, l, c, v)


def long_sequence() -> List[CryptoCandle]:
    """20 closed M5 bars: chop, sweep below 100 at bar 10, MSS + bullish FVG [104-107], 5 bars above the gap,
    then the last bar retraces into the gap and closes above its 50% level (105.5)."""
    bars = [_c(i, 105, 106, 104, 105.2) for i in range(8)]
    bars += [_c(8, 104, 104.5, 103, 103.2), _c(9, 103.2, 104, 103, 103.4)]
    bars.append(_c(10, 103.2, 103.4, 99.0, 101.0, 2500))      # sweep: low 99 < reference low 100
    bars.append(_c(11, 101.0, 104.0, 100.8, 103.8, 3000))     # displacement
    bars.append(_c(12, 103.8, 107.5, 103.6, 107.2, 3500))     # MSS: close 107.2 > swing high 106
    bars.append(_c(13, 107.2, 108.5, 107.0, 108.0, 1500))     # completes FVG: low 107 > bar 11 high 104
    bars += [_c(i, 108, 108.8, 107.3, 108.2) for i in range(14, 19)]
    bars.append(_c(19, 108.0, 108.2, 106.2, 106.6, 1200))     # first retest of the gap, closes above CE
    return bars


def mirror(bars: List[CryptoCandle], axis: float = 200.0) -> List[CryptoCandle]:
    return [CryptoCandle(b.timestamp, axis - b.open, axis - b.low, axis - b.high, axis - b.close, b.volume) for b in bars]


M15 = [_c(i, 104, 110, 100, 106, 1000, 900) for i in range(30)]       # reference range 100..110
H1 = [_c(i, 104, 110, 100, 106, 5000, 3600) for i in range(15)]


class TestEngineAV2(unittest.TestCase):
    def setUp(self):
        self.engine = ICTLiquidityEngine()

    def test_long_sequence_confirms(self):
        opp = self.engine.evaluate("BTCUSDT", long_sequence(), H1, M15)
        self.assertIsNotNone(opp, self.engine.last_reject)
        self.assertEqual(opp.direction, "LONG")
        self.assertEqual(opp.engine, "A_ICT_LIQUIDITY")
        self.assertAlmostEqual(opp.current_price, 106.6)
        self.assertAlmostEqual(opp.stop_loss, round(99.0 * 0.998, 2))
        self.assertGreater(opp.target_2, opp.target_1)
        self.assertGreater(opp.target_1, opp.current_price)
        self.assertEqual(self.engine.stages["long_confirmed"], 1)

    def test_short_sequence_confirms(self):
        opp = self.engine.evaluate("BTCUSDT", mirror(long_sequence()), mirror(H1), mirror(M15))
        self.assertIsNotNone(opp, self.engine.last_reject)
        self.assertEqual(opp.direction, "SHORT")
        self.assertAlmostEqual(opp.current_price, 200 - 106.6)
        self.assertAlmostEqual(opp.stop_loss, round((200 - 99.0) * 1.002, 2))
        self.assertLess(opp.target_1, opp.current_price)
        self.assertEqual(self.engine.stages["short_confirmed"], 1)

    def test_close_below_ce_invalidates(self):
        bars = long_sequence()
        bars[-1] = _c(19, 108.0, 108.2, 104.8, 105.0)          # close 105.0 < CE 105.5
        self.assertIsNone(self.engine.evaluate("BTCUSDT", bars, H1, M15))
        self.assertIn("invalidated_below_ce", self.engine.last_reject)
        self.assertEqual(self.engine.stages["long_invalidated"], 1)

    def test_second_touch_is_not_an_entry(self):
        bars = long_sequence()
        bars[18] = _c(18, 108.0, 108.3, 106.9, 107.6)          # an earlier bar already traded into the gap
        self.assertIsNone(self.engine.evaluate("BTCUSDT", bars, H1, M15))
        self.assertIn("stale_touch", self.engine.last_reject)

    def test_sweep_outside_window_expires(self):
        bars = long_sequence()[:-1]
        bars += [_c(i, 108, 108.8, 107.3, 108.2) for i in range(19, 29)]   # 10 more bars: the sweep ages out
        bars.append(_c(29, 108.0, 108.2, 106.2, 106.6))
        self.assertIsNone(self.engine.evaluate("BTCUSDT", bars, H1, M15))
        self.assertIn("long:no_sweep", self.engine.last_reject)

    def test_no_sweep_no_signal(self):
        bars = [_c(i, 105, 106, 104, 105.2) for i in range(20)]
        self.assertIsNone(self.engine.evaluate("BTCUSDT", bars, H1, M15))
        self.assertEqual(self.engine.stages["long_sweep"], 0)
        self.assertEqual(self.engine.stages["long_evaluated"], 1)

    def test_h1_fallback_reference_when_no_m15(self):
        opp = self.engine.evaluate("BTCUSDT", long_sequence(), H1, None)
        self.assertIsNotNone(opp, self.engine.last_reject)
        self.assertEqual(opp.direction, "LONG")

    def test_stage_report_lists_both_sides(self):
        self.engine.evaluate("BTCUSDT", long_sequence(), H1, M15)
        rep = self.engine.stage_report()
        self.assertIn("long:", rep)
        self.assertIn("short:", rep)
        self.assertIn("confirmed 1", rep)

    def test_v1_misses_the_same_valid_sequence(self):
        """Documents the V1 defect: the reference window overlaps the sweep window, so this valid
        sequence is invisible to it. If this ever starts passing a signal, the V1 copy was changed."""
        self.assertIsNone(ICTLiquidityEngineV1().evaluate("BTCUSDT", long_sequence(), H1, M15))


class TestV2ResearchProfile(unittest.TestCase):
    def setUp(self):
        self.storage = CryptoStorageEngine(db_path=":memory:")
        self.storage.set_mode("SIMULATED_PAPER")
        self.storage.set_strategy_profile("V2_RESEARCH")
        self.risk = CryptoRiskEngine()
        self.oms = CryptoOrderManager(self.storage)

    def test_profile_helpers(self):
        v2 = STRATEGY_PROFILES["V2_RESEARCH"]
        self.assertAlmostEqual(profile_t1_fraction(v2), 0.30)
        self.assertEqual(profile_max_positions(v2), 2)
        self.assertAlmostEqual(profile_t1_fraction(STRATEGY_PROFILES["FAST_SCALPER"]), 0.5)
        self.assertEqual(profile_max_positions(STRATEGY_PROFILES["FAST_SCALPER"]), 3)
        self.assertEqual(profile_max_positions({"max_positions": 99}), 3)   # never above the global cap

    def test_baseline_defaults_untouched(self):
        fs = STRATEGY_PROFILES["FAST_SCALPER"]
        self.assertEqual((fs["risk_per_trade_pct"], fs["target_1_r"], fs["target_2_r"], fs["max_daily_drawdown_pct"]),
                         (0.35, 0.40, 0.80, 3.0))
        from crypto_sentinel.config import DEFAULT_STRATEGY_PROFILE
        self.assertEqual(DEFAULT_STRATEGY_PROFILE, "FAST_SCALPER")

    def test_two_position_cap(self):
        account = self.storage.get_account()
        self.assertEqual(account.strategy_profile, "V2_RESEARCH")
        opp = AnalysisOpportunity("SOLUSDT", "B_MOMENTUM_IMP", "LONG", "SETUP", 0.9, "r", 100.0, 99.0, 101.0, 102.0, 1.0)
        two_open = [CryptoPosition("P1", "ADAUSDT", "E", "LONG", 1.0, 10, 0.98, 0.98, 1.02, 1.04, entry_time=1.0),
                    CryptoPosition("P2", "LINKUSDT", "E", "SHORT", 20.0, 1, 20.4, 20.4, 19.6, 19.2, entry_time=1.0)]
        ok, _, reason = self.risk.approve_trade(account, opp, two_open, "L1", last_trade_time=1.0)
        self.assertFalse(ok)
        self.assertIn("Max concurrent positions (2)", reason)
        ok, qty, reason = self.risk.approve_trade(account, opp, two_open[:1], "L1", last_trade_time=1.0)
        self.assertTrue(ok, reason)
        self.assertLessEqual(qty * 1.0, 4.0 + 1e-9)       # $4 cap on a $1 stop distance -> at most 4 units

    def test_target1_closes_thirty_percent(self):
        account = self.storage.get_account()
        start_balance = account.balance
        opp = AnalysisOpportunity("SOLUSDT", "B_MOMENTUM_IMP", "LONG", "SETUP", 0.9, "r", 100.0, 98.0, 0.0, 0.0, 1.0)
        pos = self.oms.open_position(opp, qty=1.0, mode="SIMULATED_PAPER")
        self.assertAlmostEqual(pos.target_1, 102.0)      # 1R
        self.assertAlmostEqual(pos.target_2, 104.0)      # 2R
        self.oms.update_position_with_price(pos, 102.1, account)
        self.assertTrue(pos.t1_hit)
        banked = self.storage.get_account().balance - start_balance
        self.assertAlmostEqual(banked, round(2.1 * 0.30, 2), places=2)     # 30% of the position at +2.1
        self.oms.update_position_with_price(pos, 103.0, self.storage.get_account())
        self.assertAlmostEqual(pos.unrealized_pnl, round(3.0 * 0.70, 2), places=2)   # 70% still running


if __name__ == "__main__":
    unittest.main()
