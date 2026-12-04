"""Keeps every finished paper trade of the Polymarket bots in files on this computer (user's go-ahead 2026-12-03).

WHY  The bots keep their trade list only in memory (up to 200 trades each), so every restart or deploy wipes it,
     and the free Render server has no lasting disk. To judge the bots at their checkpoints (about 150 trades) we
     need every trade, so the Mac collects them:
       - local bots: read straight from memory every few minutes;
       - online bots: fetched from the Render server's /api/polymarket/trades (or, before that page is deployed,
         from /api/polymarket/state, which shows only the last 15 trades per bot).
     A trade is written once, when its round has been over for a few minutes (so its review is usually in).
     It polls every 10 minutes and asks for gzip, to keep the online server's data use small (the server holds
     200 trades per bot, many hours of trading, so nothing is missed between polls).
FILES  real_data/bot_trades/<online|local>/<bot>.jsonl, one JSON trade per line, oldest first.
OFF    Never runs on Render itself (RENDER_EXTERNAL_URL set). TRADE_ARCHIVE=0 turns it off;
       TRADE_ARCHIVE_ONLINE_URL="" stops the online fetch. It only reads and writes files; it never trades.
"""
import gzip
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional

DEFAULT_ONLINE_URL = "https://ict-sentinel-ai-c3d9.onrender.com"
DEFAULT_DIR = os.path.join("real_data", "bot_trades")
SETTLE_WAIT_S = 180          # write a trade once its round ended this long ago (its review is usually done)
ROUND_S = 300


def trade_key(h: Dict) -> str:
    return f"{h.get('round_ts')}|{h.get('side')}|{h.get('opened')}"


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:                                      # noqa: BLE001
        return ssl.create_default_context()


def http_json(url: str, timeout: float = 60) -> Dict:
    """GET a JSON page, asking for gzip: the online server then sends about a tenth of the bytes (its free plan
    has a small monthly data allowance; 2026-12-04 it was suspended)."""
    req = urllib.request.Request(url, headers={"User-Agent": "trade-archive", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
        body = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            body = gzip.decompress(body)
        return json.loads(body.decode("utf-8"))


def histories_from_state(state: Dict) -> Dict[str, List[Dict]]:
    """Every bot's trade list out of a /api/polymarket/state reply (or a saved snapshot of one)."""
    out = {}
    for k, v in (state or {}).items():
        if isinstance(v, dict) and isinstance(v.get("history"), list):
            out[k] = v["history"]
    return out


class TradeArchive:
    def __init__(self, base_dir: str = DEFAULT_DIR, online_url: Optional[str] = DEFAULT_ONLINE_URL,
                 local_source: Optional[Callable[[], Dict[str, List[Dict]]]] = None,
                 fetch: Callable[[str], Dict] = http_json, now: Callable[[], float] = time.time):
        self.base_dir = base_dir
        self.online_url = (online_url or "").rstrip("/")
        self.local_source = local_source
        self.fetch = fetch
        self.now = now
        self.seen: Dict[str, Dict[str, set]] = {}
        self.last_round: Dict[str, int] = {}
        self.last_poll: Dict[str, object] = {}
        self._lock = threading.Lock()
        self._load()

    # ------------------------------------------------------------ files
    def path(self, source: str, bot: str) -> str:
        return os.path.join(self.base_dir, source, f"{bot}.jsonl")

    def _load(self):
        for source in ("online", "local"):
            d = os.path.join(self.base_dir, source)
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                if not name.endswith(".jsonl"):
                    continue
                bot = name[:-6]
                keys = self.seen.setdefault(source, {}).setdefault(bot, set())
                with open(os.path.join(d, name), encoding="utf-8") as f:
                    for line in f:
                        try:
                            h = json.loads(line)
                        except ValueError:
                            continue
                        keys.add(trade_key(h))
                        self.last_round[source] = max(self.last_round.get(source, 0), int(h.get("round_ts") or 0))

    def add(self, source: str, bots: Dict[str, Iterable[Dict]]) -> int:
        """Append the finished trades not yet on file; returns how many were written."""
        cutoff = self.now() - SETTLE_WAIT_S
        written = 0
        with self._lock:
            for bot, trades in (bots or {}).items():
                keys = self.seen.setdefault(source, {}).setdefault(bot, set())
                new = []
                for h in trades or []:
                    if not isinstance(h, dict) or h.get("status") not in ("WON", "LOST"):
                        continue
                    rt = int(h.get("round_ts") or 0)
                    if rt + ROUND_S > cutoff:                # round ended too recently: wait for its review
                        continue
                    k = trade_key(h)
                    if k in keys:
                        continue
                    keys.add(k)
                    new.append(h)
                if not new:
                    continue
                os.makedirs(os.path.dirname(self.path(source, bot)), exist_ok=True)
                stamp = datetime.fromtimestamp(self.now(), timezone.utc).isoformat()
                with open(self.path(source, bot), "a", encoding="utf-8") as f:
                    for h in sorted(new, key=lambda x: (int(x.get("round_ts") or 0), str(x.get("opened")))):
                        f.write(json.dumps({"bot": bot, "source": source, "archived_at": stamp, **h}) + "\n")
                        self.last_round[source] = max(self.last_round.get(source, 0), int(h.get("round_ts") or 0))
                        written += 1
        return written

    # ------------------------------------------------------------ one poll
    def fetch_online(self) -> Dict[str, List[Dict]]:
        since = max(0, self.last_round.get("online", 0) - 3600)
        try:
            data = self.fetch(f"{self.online_url}/api/polymarket/trades?since={since}")
            return data.get("bots") or {}
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        return histories_from_state(self.fetch(f"{self.online_url}/api/polymarket/state?lite=1"))

    def poll_once(self) -> Dict[str, object]:
        res: Dict[str, object] = {"ts": self.now()}
        if self.local_source is not None:
            try:
                res["local"] = self.add("local", self.local_source())
            except Exception as e:                         # noqa: BLE001
                res["local_error"] = str(e)
        if self.online_url:
            try:
                res["online"] = self.add("online", self.fetch_online())
            except Exception as e:                         # noqa: BLE001
                res["online_error"] = str(e)
        self.last_poll = res
        return res

    def seed_from_snapshots(self, paths: Iterable[str]) -> int:
        """Add the trades kept in saved state snapshots (file names say 'online' or 'local')."""
        n = 0
        for p in paths:
            source = "online" if "online" in os.path.basename(p) else "local" if "local" in os.path.basename(p) else None
            if source is None:
                continue
            try:
                with open(p, encoding="utf-8") as f:
                    n += self.add(source, histories_from_state(json.load(f)))
            except (OSError, ValueError):
                continue
        return n

    def counts(self) -> Dict[str, Dict[str, int]]:
        return {s: {b: len(k) for b, k in sorted(bots.items())} for s, bots in self.seen.items()}

    def start(self, interval: int = 600) -> threading.Thread:
        def loop():
            while True:
                r = self.poll_once()
                errs = [f"{k}: {v}" for k, v in r.items() if k.endswith("_error")]
                if errs:
                    print(f"[trade-archive] {'; '.join(errs)}", flush=True)
                time.sleep(interval)

        th = threading.Thread(target=loop, name="trade-archive", daemon=True)
        th.start()
        return th


def archive_enabled() -> bool:
    return not os.environ.get("RENDER_EXTERNAL_URL", "").strip() and os.environ.get("TRADE_ARCHIVE", "1") != "0"


def start_trade_archive(local_source: Callable[[], Dict[str, List[Dict]]]) -> Optional[TradeArchive]:
    if not archive_enabled():
        return None
    a = TradeArchive(base_dir=os.environ.get("TRADE_ARCHIVE_DIR", DEFAULT_DIR),
                     online_url=os.environ.get("TRADE_ARCHIVE_ONLINE_URL", DEFAULT_ONLINE_URL),
                     local_source=local_source)
    a.start()
    print(f"[*] trade archive: saving every finished bot trade to {a.base_dir}/ (local + online)", flush=True)
    return a
