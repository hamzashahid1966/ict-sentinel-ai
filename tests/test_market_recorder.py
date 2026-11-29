import gzip
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone

from research import market_recorder as mr


def event(closed=False, prices=("0.5", "0.5"), ptb=None, up_first=True):
    outcomes = ["Up", "Down"] if up_first else ["Down", "Up"]
    tokens = ["tokU", "tokD"] if up_first else ["tokD", "tokU"]
    return [{"eventMetadata": {"priceToBeat": ptb} if ptb is not None else None,
             "markets": [{"outcomes": json.dumps(outcomes), "clobTokenIds": json.dumps(tokens),
                          "outcomePrices": json.dumps(list(prices)), "closed": closed, "conditionId": "0xabc",
                          "orderPriceMinTickSize": 0.01, "orderMinSize": 5, "feeType": "crypto_fees_v2",
                          "feeSchedule": {"rate": 0.01, "exponent": 1, "takerOnly": True}}]}]


class TestRounds(unittest.TestCase):
    def test_round_starts_including_4h_offset(self):
        t = datetime(2026, 11, 28, 7, 12, 30, tzinfo=timezone.utc).timestamp()
        utc = lambda s: datetime.fromtimestamp(s, timezone.utc).strftime("%H:%M")
        self.assertEqual(utc(mr.round_start("5m", t)), "07:10")
        self.assertEqual(utc(mr.round_start("15m", t)), "07:00")
        self.assertEqual(utc(mr.round_start("1h", t)), "07:00")
        self.assertEqual(utc(mr.round_start("4h", t)), "05:00")         # 4h rounds: 01, 05, 09, 13, 17, 21 UTC
        t2 = datetime(2026, 11, 28, 0, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(utc(mr.round_start("4h", t2)), "21:00")

    def test_wanted_is_current_and_next_round_of_16_markets(self):
        w = mr.Recorder.__new__(mr.Recorder).wanted(1795700000)
        self.assertEqual(len(w), 32)
        self.assertEqual(len({(c, tf) for c, tf, _ in w}), 16)

    def test_parse_event_tokens_fees_result(self):
        info = mr.parse_event(event(up_first=False))
        self.assertEqual((info["up_token"], info["down_token"]), ("tokU", "tokD"))
        self.assertEqual(info["fee_type"], "crypto_fees_v2")
        self.assertIsNone(info["result"])
        done = mr.parse_event(event(closed=True, prices=("0", "1"), ptb=59850.5))
        self.assertEqual((done["result"], done["price_to_beat"]), ("DOWN", 59850.5))
        self.assertIsNone(mr.parse_event([]))

    def test_top_levels_best_first(self):
        book = {"bids": [{"price": "0.40", "size": "5"}, {"price": "0.42", "size": "7"}],
                "asks": [{"price": "0.47", "size": "3"}, {"price": "0.45", "size": "9"}]}
        self.assertEqual(mr.top_levels(book), ("0.42:7,0.4:5", "0.45:9,0.47:3"))


class TestStorage(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_rounds_db_ids_and_settle(self):
        r = mr.RoundsDB(os.path.join(self.dir, "rounds.db"))
        up, dn = r.add_round("btc", "5m", 1795700100, mr.parse_event(event()))
        self.assertNotEqual(up, dn)
        self.assertEqual(r.add_round("btc", "5m", 1795700100, mr.parse_event(event())), (up, dn))   # stable ids
        self.assertEqual(len(r.unsettled(1795700100 + 400)), 1)
        r.settle("btc", "5m", 1795700100, "UP", 59000.0)
        self.assertEqual(r.unsettled(1795700100 + 400), [])
        row = r.db.execute("select result, price_to_beat, fee_type from rounds").fetchone()
        self.assertEqual(row, ("UP", 59000.0, "crypto_fees_v2"))

    def test_day_files_roll_over_and_compress(self):
        s = mr.DayStore(os.path.join(self.dir, "days"))
        d1 = datetime(2026, 11, 28, 23, 59, 59, tzinfo=timezone.utc).timestamp()
        s.add("prices", (d1, d1, "btc", "binance", 60000.0))
        s.flush(d1)
        s.add("prices", (d1 + 2, d1 + 2, "btc", "binance", 60001.0))
        s.flush(d1 + 2)                                     # new UTC day: old file is compressed
        for _ in range(50):
            if os.path.exists(os.path.join(self.dir, "days", "2026-11-28.db.gz")):
                break
            time.sleep(0.1)
        gz = os.path.join(self.dir, "days", "2026-11-28.db.gz")
        self.assertTrue(os.path.exists(gz))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "days", "2026-11-28.db")))
        out = os.path.join(self.dir, "check.db")
        with gzip.open(gz) as f, open(out, "wb") as g:
            g.write(f.read())
        self.assertEqual(sqlite3.connect(out).execute("select count(*) from prices").fetchone()[0], 1)
        s.close()
        new = sqlite3.connect(os.path.join(self.dir, "days", "2026-11-29.db"))
        self.assertEqual(new.execute("select price from prices").fetchone()[0], 60001.0)


class TestMessages(unittest.TestCase):
    def setUp(self):
        self.rec = mr.Recorder(tempfile.mkdtemp())
        self.rec.assets = {"tokU": (1, "btc", "5m", 1795700100), "tokD": (2, "btc", "5m", 1795700100)}

    def test_quotes_change_only_and_from_price_change(self):
        self.rec.on_clob({"event_type": "best_bid_ask", "asset_id": "tokU", "best_bid": "0.55", "best_ask": "0.56",
                          "timestamp": "1795700110000"})
        self.rec.on_clob({"event_type": "best_bid_ask", "asset_id": "tokU", "best_bid": "0.55", "best_ask": "0.56"})
        self.rec.on_clob([{"event_type": "price_change", "price_changes": [
            {"asset_id": "tokD", "best_bid": "0.44", "best_ask": "0.45"},
            {"asset_id": "unknown", "best_bid": "0.1", "best_ask": "0.2"}]}])
        q = self.rec.store.buf["quotes"]
        self.assertEqual([(r[2], r[3], r[4]) for r in q], [(1, 0.55, 0.56), (2, 0.44, 0.45)])
        self.assertAlmostEqual(q[0][1], 1795700110.0)

    def test_trades_with_side(self):
        self.rec.on_clob({"event_type": "last_trade_price", "asset_id": "tokD", "price": "0.44", "size": "12.5",
                          "side": "BUY", "timestamp": "1795700120000"})
        self.assertEqual(self.rec.store.buf["trades"][0][2:], (2, 0.44, 12.5, "BUY"))


if __name__ == "__main__":
    unittest.main()
