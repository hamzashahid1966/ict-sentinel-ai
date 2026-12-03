"""Binance 1-minute volume around a paper trade (user's request 2026-12-03), recorded so the bots' checkpoints can
check whether trades taken in very-high-volume moments lose more often.

research/pm_volume_filter_test.py: on 60 days of BTC/ETH the side ahead with 2-3 minutes left held 3-6 points
BETTER than our model in quiet minutes and up to 5 points WORSE when the last minute's volume was 3x+ normal
(clear on BTC, weak on ETH); after a 4x+ volume round the next round flipped ~60%. On 5 days of real Polymarket
trades no volume filter helped yet, so nothing filters on this - it is only recorded.

  vr              volume of the last full minute / median 1-minute volume of the 60 minutes before it
  group           low (<0.7) / normal (0.7-1.5) / high (1.5-3) / very high (3+), as in the research
  rise            last full minute >= 2x the average of the 5 minutes before it
  prev_round_vr   (when the round is given) the previous 5-minute round's volume / median of the 12 rounds before
"""
import json
import ssl
import statistics
import threading
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

try:
    import certifi
    _CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:                                            # pragma: no cover
    _CTX = ssl.create_default_context()
HOSTS = ("https://api.binance.com", "https://data-api.binance.vision")
_cache: Dict[Tuple[str, int], List[Tuple[int, float]]] = {}
_lock = threading.Lock()


def _klines(coin: str, end_ts: float) -> Optional[List[Tuple[int, float]]]:
    """(minute start, volume) for the 70 minutes up to end_ts; cached per coin and minute."""
    key = (coin.upper(), int(end_ts) // 60)
    with _lock:
        if key in _cache:
            return _cache[key]
    for host in HOSTS:
        try:
            url = (f"{host}/api/v3/klines?symbol={coin.upper()}USDT&interval=1m&limit=70"
                   f"&endTime={int(end_ts) * 1000}")
            req = urllib.request.Request(url, headers={"User-Agent": "sentinel-research"})
            with urllib.request.urlopen(req, timeout=5, context=_CTX) as res:
                rows = [(int(x[0]) // 1000, float(x[5])) for x in json.loads(res.read())]
        except Exception:
            continue
        with _lock:
            _cache[key] = rows
            for old in sorted(_cache)[:-20]:
                del _cache[old]
        return rows
    return None


def group(vr: Optional[float]) -> Optional[str]:
    if vr is None:
        return None
    return "low" if vr < 0.7 else "normal" if vr < 1.5 else "high" if vr < 3 else "very high"


def volume_info(coin: str, ts: float, round_ts: Optional[int] = None) -> Optional[Dict[str, Any]]:
    rows = _klines(coin, ts)
    if not rows:
        return None
    vol = dict(rows)
    m = int(ts) // 60 * 60 - 60                              # the last full minute before ts
    if m not in vol:
        return None
    prev = [vol[m - 60 * i] for i in range(1, 61) if m - 60 * i in vol]
    if len(prev) < 40:
        return None
    med = statistics.median(prev) or 1e-9
    p5 = [vol[m - 60 * i] for i in range(1, 6) if m - 60 * i in vol]
    vr = vol[m] / med
    out: Dict[str, Any] = {"vr": round(vr, 2), "group": group(vr), "vol_1m": round(vol[m], 2),
                           "median_1m": round(med, 2), "rise": bool(p5) and vol[m] >= 2 * statistics.fmean(p5)}
    if round_ts is not None:
        sums = []
        for k in range(13):
            start = round_ts - 300 * (k + 1)
            mins = [vol.get(start + 60 * i) for i in range(5)]
            sums.append(None if None in mins else sum(mins))
        rest = [x for x in sums[1:] if x is not None]
        if sums[0] is not None and len(rest) >= 8:
            out["prev_round_vr"] = round(sums[0] / (statistics.median(rest) or 1e-9), 2)
    return out


def record_async(snapshot: Dict[str, Any], coin: str, ts: float, round_ts: Optional[int] = None) -> threading.Thread:
    """Fill snapshot["volume"] in the background so the trade itself is never slowed down."""
    def run():
        try:
            snapshot["volume"] = volume_info(coin, ts, round_ts)
        except Exception:
            snapshot["volume"] = None
    th = threading.Thread(target=run, name="volume-probe", daemon=True)
    th.start()
    return th
