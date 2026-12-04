import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from polymarket_sentinel import trade_archive as ta

NOW = 1796300000


def trade(rt, status="WON", side="UP", pnl=5.0):
    return {"round_ts": rt, "side": side, "entry": 0.6, "pnl": pnl, "status": status,
            "opened": f"t{rt}", "review": None}


def lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f]


class TestTradeArchive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **kw):
        return ta.TradeArchive(base_dir=self.dir, now=lambda: NOW, **kw)

    def test_writes_each_finished_trade_once_oldest_first(self):
        a = self.make(online_url=None)
        old1, old2 = NOW - 3000, NOW - 2400
        self.assertEqual(a.add("local", {"btc_flip": [trade(old2), trade(old1, "LOST")]}), 2)
        self.assertEqual(a.add("local", {"btc_flip": [trade(old2), trade(old1, "LOST")]}), 0)
        got = lines(a.path("local", "btc_flip"))
        self.assertEqual([x["round_ts"] for x in got], [old1, old2])
        self.assertEqual(got[0]["bot"], "btc_flip")
        self.assertEqual(got[0]["source"], "local")

    def test_waits_for_recent_rounds_and_skips_open_trades(self):
        a = self.make(online_url=None)
        recent = NOW - 300 - 60                       # round ended 60 s ago: review not in yet
        n = a.add("local", {"x": [trade(recent), {"round_ts": NOW - 3000, "status": "OPEN"}]})
        self.assertEqual(n, 0)
        self.assertFalse(os.path.exists(a.path("local", "x")))

    def test_remembers_trades_after_a_restart(self):
        a = self.make(online_url=None)
        a.add("online", {"eth_sure": [trade(NOW - 4000)]})
        b = self.make(online_url=None)
        self.assertEqual(b.add("online", {"eth_sure": [trade(NOW - 4000), trade(NOW - 3700)]}), 1)
        self.assertEqual(b.counts()["online"]["eth_sure"], 2)

    def test_online_uses_trades_page_with_since(self):
        urls = []

        def fetch(url):
            urls.append(url)
            return {"bots": {"btc_late_fair": [trade(NOW - 5000)]}}

        a = self.make(online_url="https://example.test/", fetch=fetch)
        r = a.poll_once()
        self.assertEqual(r["online"], 1)
        self.assertEqual(urls[0], "https://example.test/api/polymarket/trades?since=0")
        a.poll_once()
        self.assertEqual(urls[1], f"https://example.test/api/polymarket/trades?since={NOW - 5000 - 3600}")

    def test_online_falls_back_to_state_page_before_deploy(self):
        def fetch(url):
            if "/trades" in url:
                raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b""))
            return {"btc_flip": {"history": [trade(NOW - 5000)]}, "live_account": {"mode": "PAPER"}}

        a = self.make(online_url="https://example.test", fetch=fetch)
        self.assertEqual(a.poll_once()["online"], 1)

    def test_errors_are_reported_not_raised(self):
        def boom():
            raise RuntimeError("local broke")

        def fetch(url):
            raise OSError("offline")

        a = self.make(online_url="https://example.test", fetch=fetch, local_source=boom)
        r = a.poll_once()
        self.assertIn("local broke", r["local_error"])
        self.assertIn("offline", r["online_error"])

    def test_seed_from_snapshots_by_file_name(self):
        p = os.path.join(self.dir, "pm_online_state_x.json")
        with open(p, "w") as f:
            json.dump({"eth_flip": {"history": [trade(NOW - 6000)]}}, f)
        a = self.make(online_url=None)
        self.assertEqual(a.seed_from_snapshots([p]), 1)
        self.assertEqual(a.counts()["online"]["eth_flip"], 1)

    def test_never_runs_on_render(self):
        with patch.dict(os.environ, {"RENDER_EXTERNAL_URL": "https://x.onrender.com"}):
            self.assertFalse(ta.archive_enabled())
        with patch.dict(os.environ, {"RENDER_EXTERNAL_URL": "", "TRADE_ARCHIVE": "0"}):
            self.assertFalse(ta.archive_enabled())
        with patch.dict(os.environ, {"RENDER_EXTERNAL_URL": "", "TRADE_ARCHIVE": "1"}):
            self.assertTrue(ta.archive_enabled())


class TestHttpJson(unittest.TestCase):
    def _resp(self, body, enc):
        class R:
            headers = {"Content-Encoding": enc} if enc else {}

            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R()

    def test_asks_for_gzip_and_unpacks_it(self):
        import gzip
        seen = {}

        def fake(req, timeout, context):
            seen["enc"] = req.get_header("Accept-encoding")
            return self._resp(gzip.compress(b'{"bots": {"x": []}}'), "gzip")

        with patch.object(ta.urllib.request, "urlopen", fake):
            self.assertEqual(ta.http_json("https://example.test/a"), {"bots": {"x": []}})
        self.assertEqual(seen["enc"], "gzip")

    def test_plain_reply_still_works(self):
        with patch.object(ta.urllib.request, "urlopen", lambda req, timeout, context: self._resp(b'{"a": 1}', None)):
            self.assertEqual(ta.http_json("https://example.test/a"), {"a": 1})


class TestControllerAllTrades(unittest.TestCase):
    def test_full_lists_and_since_filter(self):
        from polymarket_sentinel.controller import POLY_BOT
        saved = POLY_BOT.btc_flip.history
        try:
            POLY_BOT.btc_flip.history = [trade(1000 + 300 * i) for i in range(40)]
            allt = POLY_BOT.all_trades()
            self.assertEqual(len(allt["btc_flip"]), 40)
            self.assertIn("btc_late_fair", allt)
            self.assertEqual(len(POLY_BOT.all_trades(since=1000 + 300 * 30)["btc_flip"]), 10)
        finally:
            POLY_BOT.btc_flip.history = saved


if __name__ == "__main__":
    unittest.main()
