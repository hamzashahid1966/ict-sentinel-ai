import unittest

from polymarket_sentinel.crypto_5m.trend_15m import Trend15mBot, fee
from unittest.mock import patch as _patch

_no_net = _patch("polymarket_sentinel.crypto_5m.day_plan.fetch_candles", return_value=[])


def setUpModule():
    _no_net.start()                      # the market check and reviews read candles: no network in tests


def tearDownModule():
    _no_net.stop()

R = 1795700700 - 1795700700 % 900          # a 15-minute round start


class FakeAnalyzer:
    """Markets keyed by round start: dict(price_up, price_down, bid_up, bid_down, winning_outcome)."""

    def __init__(self):
        self.m = {}

    def set(self, r, up_ask, down_ask, up_bid=0.0, down_bid=0.0, winner=None):
        self.m[r] = {"found": True, "price_source": "clob", "price_up": up_ask, "price_down": down_ask,
                     "bid_up": up_bid, "bid_down": down_bid, "winning_outcome": winner}

    def fetch_polymarket_market(self, coin, round_ts, timeframe="5m"):
        assert timeframe == "15m"
        return self.m.get(round_ts, {"found": False})


def local_bot(an):
    return Trend15mBot(an, stake=20.0, bankroll=400.0, auto_start=False)


class TestTrend15m(unittest.TestCase):
    def test_buys_previous_winner_for_20_dollars_from_10_seconds(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.55, 0.46, 0.54, 0.45)
        b = local_bot(an)
        b.tick(R + 5)
        self.assertIsNone(b.active)                          # before 10 s
        b.tick(R + 11)
        self.assertEqual((b.active["side"], b.active["entry"], b.active["cost"]), ("UP", 0.55, 20.0))
        self.assertAlmostEqual(b.balance, 400 - 20 - fee(20 / 0.55, 0.55))

    def test_skips_outside_50_85(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.01, 0.99, winner="DOWN")
        an.set(R, 0.62, 0.39, 0.61, 0.38)                   # DOWN at 39c
        b = local_bot(an)
        b.tick(R + 11)
        self.assertIsNone(b.active)
        an.set(R, 0.40, 0.61, 0.39, 0.60)                   # one decision per round, even if it changes
        b.tick(R + 20)
        self.assertIsNone(b.active)

    def test_skips_a_round_joined_late(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.80, 0.21, 0.79, 0.20)
        b = local_bot(an)
        b.tick(R + 300)                                      # switched on 5 minutes into the round
        self.assertIsNone(b.active)
        self.assertIn(R, b.decided_rounds)
        an.set(R, 0.99, 0.01, winner="UP")                   # the next round is traded as normal
        an.set(R + 900, 0.56, 0.45, 0.55, 0.44)
        b.tick(R + 911)
        self.assertEqual((b.active["side"], b.active["entry"]), ("UP", 0.56))

    def test_half_at_30_then_rest_at_45_and_profit_adds_up(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = local_bot(an)
        b.tick(R + 11)
        an.set(R, 0.71, 0.30, 0.70, 0.29)
        b.tick(R + 100)
        self.assertTrue(b.active["half_sold"])
        an.set(R, 0.77, 0.24, 0.76, 0.23)
        b.tick(R + 200)
        self.assertIsNone(b.active)
        h = b.history[0]
        self.assertGreater(h["pnl"], 7.5)                    # about +40% on $20 across the two halves
        self.assertAlmostEqual(b.balance, 400 + b.realized_pnl, places=6)

    def test_held_to_the_result_and_lost(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.60, 0.41, 0.59, 0.40)
        b = local_bot(an)
        b.tick(R + 11)
        an.set(R, 0.45, 0.56, 0.44, 0.55)
        b.tick(R + 600)
        an.set(R, 0.01, 0.99, 0.0, 0.98, winner="DOWN")
        b.tick(R + 905)
        self.assertIsNone(b.active)
        self.assertAlmostEqual(b.history[0]["pnl"], round(-20 - fee(20 / 0.60, 0.60), 2))
        self.assertEqual(b.history[0]["status"], "LOST")

    def test_online_profile_cashes_out_all_at_40(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.60, 0.41, 0.59, 0.40)
        b = Trend15mBot(an, stake=20.0, bankroll=400.0, min_price=0.0, max_price=0.65, entry_seconds=30,
                        half_at=None, rest_at=None, single_tp=0.40, late_exit_seconds=None, auto_start=False)
        b.tick(R + 15)
        self.assertIsNone(b.active)                          # online rule decides at 30 s
        b.tick(R + 31)
        self.assertIsNotNone(b.active)
        an.set(R, 0.89, 0.12, 0.88, 0.11)
        b.tick(R + 120)
        self.assertIsNone(b.active)
        self.assertGreater(b.history[0]["pnl"], 8.0)

    def test_paused_bot_does_not_trade(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.55, 0.46, 0.54, 0.45)
        b = local_bot(an)
        b.toggle()
        b.tick(R + 11)
        self.assertIsNone(b.active)



class TestTrend15mTp40Late5(unittest.TestCase):
    """User's choice 2026-11-29: sell everything at +40%; in the last 5 minutes sell if under 40c."""

    def bot(self, an):
        return Trend15mBot(an, stake=20.0, bankroll=400.0, half_at=None, rest_at=None, single_tp=0.40,
                           late_exit_seconds=300, late_exit_price=0.40, limit_exits=False, auto_start=False)

    def test_sells_everything_at_40_percent(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = self.bot(an)
        b.tick(R + 11)
        an.set(R, 0.70, 0.31, 0.69, 0.30)                    # +33% after fees: hold
        b.tick(R + 100)
        self.assertIsNotNone(b.active)
        an.set(R, 0.75, 0.26, 0.74, 0.25)                    # +44% after fees: sell everything
        b.tick(R + 101)
        self.assertIsNone(b.active)
        self.assertIn("cashed out (+40%)", " ".join(b.history[0]["notes"]))

    def test_last_five_minutes_under_40c_sells(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = self.bot(an)
        b.tick(R + 11)
        an.set(R, 0.36, 0.65, 0.35, 0.64)                    # going the wrong way
        b.tick(R + 500)                                      # 6:40 left: still held
        self.assertIsNotNone(b.active)
        b.tick(R + 601)                                      # 4:59 left and under 40c: sold
        self.assertIsNone(b.active)
        h = b.history[0]
        self.assertIn("sold in the last 5 min (under 40c)", " ".join(h["notes"]))
        self.assertAlmostEqual(h["pnl"], round(40 * 0.35 - fee(40, 0.35) - 20 - fee(40, 0.50), 2), places=2)

    def test_last_five_minutes_above_40c_holds_to_the_result(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = self.bot(an)
        b.tick(R + 11)
        an.set(R, 0.46, 0.55, 0.45, 0.54)                    # behind, but not under 40c
        b.tick(R + 700)
        self.assertIsNotNone(b.active)


if __name__ == "__main__":
    unittest.main()


class TestTrend15mLimitSells(unittest.TestCase):
    def test_local_profile_rests_orders_and_fills_them_without_fees(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = Trend15mBot(an, stake=20.0, bankroll=400.0, limit_exits=True, auto_start=False)
        b.tick(R + 11)                                       # 40 shares, fee 50c
        self.assertEqual(b.get_state()["active_trade"]["limit_prices"], {"half": 0.67, "rest": 0.74})
        an.set(R, 0.67, 0.34, 0.66, 0.33)
        b.tick(R + 100)
        self.assertFalse(b.active["half_sold"])              # bid 66c: waits
        an.set(R, 0.68, 0.33, 0.67, 0.32)
        b.tick(R + 101)
        self.assertTrue(b.active["half_sold"])               # bid 67c: half filled at 67c
        an.set(R, 0.81, 0.20, 0.80, 0.19)
        b.tick(R + 200)
        self.assertIsNone(b.active)
        h = b.history[0]
        self.assertAlmostEqual(h["settle_price"], 0.74)      # at the order's price
        self.assertAlmostEqual(h["pnl"], round(20 * 0.67 - 10.25 + 20 * 0.74 - 10.25, 2))
        self.assertAlmostEqual(b.fees_paid, 0.5)             # only the buy fee
        self.assertAlmostEqual(b.balance, 400 + b.realized_pnl, places=6)

    def test_late_exit_and_online_default_unchanged(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = Trend15mBot(an, stake=20.0, bankroll=400.0, limit_exits=True, auto_start=False)
        b.tick(R + 11)
        an.set(R, 0.21, 0.80, 0.20, 0.79)
        b.tick(R + 900 - 30)
        self.assertIsNone(b.active)
        self.assertEqual(b.history[0]["result"], "late exit")
        self.assertFalse(Trend15mBot(an, auto_start=False).limit_exits)   # off unless asked for


class TestTrend15mHoldToClose(unittest.TestCase):
    def test_no_targets_no_late_exit_means_hold_to_the_result(self):
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = Trend15mBot(an, stake=20.0, bankroll=400.0, half_at=None, rest_at=None, single_tp=None,
                        late_exit_seconds=None, limit_exits=False, auto_start=False)
        b.tick(R + 11)
        an.set(R, 0.97, 0.04, 0.96, 0.03)
        b.tick(R + 300)                                     # far above every old target: still held
        an.set(R, 0.10, 0.91, 0.09, 0.90)
        b.tick(R + 870)                                     # last minute under 30c: still held
        self.assertIsNotNone(b.active)
        an.set(R, 0.01, 0.99, 0.0, 0.99, winner="DOWN")
        b.tick(R + 905)
        self.assertIsNone(b.active)
        self.assertEqual(b.history[0]["status"], "LOST")
        self.assertIn("held to the result", b.history[0]["notes"][0])


class TestTrend15mFlattenReset(unittest.TestCase):
    def test_flatten_and_reset_clears_everything(self):
        import tempfile, os, json
        an = FakeAnalyzer()
        an.set(R - 900, 0.99, 0.01, winner="UP")
        an.set(R, 0.50, 0.51, 0.49, 0.50)
        b = Trend15mBot(an, stake=20.0, bankroll=400.0, day_target=25.0, day_loss_limit=30.0, auto_start=False)
        path = os.path.join(tempfile.mkdtemp(), "day_plan_15m.json")
        b.day_guard.attach(path)
        b.tick(R + 11)
        self.assertIsNotNone(b.active)
        b.history = [{"pnl": -20.0}]
        b.day_guard.day_pnl, b.day_guard.loss_streak, b.day_guard.need_agree = -20.0, 2, True
        out = b.flatten_and_reset()
        self.assertTrue(out["ok"])
        self.assertEqual(out["closed"], 1)
        self.assertIsNone(b.active)
        self.assertEqual((b.balance, b.history, b.realized_pnl), (400.0, [], 0.0))
        self.assertEqual((b.day_guard.day_pnl, b.day_guard.loss_streak, b.day_guard.need_agree), (0.0, 0, False))
        self.assertEqual(json.load(open(path))["day_pnl"], 0.0)          # the saved day plan is fresh too

