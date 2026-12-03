"""Late-favourite paper bot for Polymarket's BTC 5-minute rounds (experiment, user's go-ahead 2026-11-30).

RULE (fixed before testing on new data, so the result is honest)
  ENTRY  between 120 s and 90 s before the round closes, buy $10 of the side the market already favours,
         only while its price is 60-80c (if neither side is in that band, skip the round).
  EXIT   none: hold to the result (Polymarket's result; same settlement as the 15M bot).
  COSTS  taker fee 0.05 * p * (1 - p) per share.
WHY      On 3 recorded days (Nov 28-30, research/pm5m_fair_value_test.py) favourites at 60-80c with 90-120 s
         left won 77-81% while their price said ~71% (+$0.75 to +$1.36 per $10 trade, every day green). Nearby
         settings did not, so it may be luck: this paper bot tests it on rounds it has never seen.
         No day plan, so it trades every qualifying round and collects data quickly.
FILTER   (optional, second paper bot "LATE-F", user's go-ahead 2026-11-30, fixed before testing)
         skip_hours=(12, 24): no trades from 12:00 to 23:59 UTC (US hours). On Nov 28-30 the rule made +$170
         in 00-12 UTC and lost -$68 in 12-24 UTC; online on Nov 30 it lost 8 of 15 trades after 14:40 UTC.
         max_speed=5.0: skip when BTC moved >= $5 a second (RMS of 1-second moves over the last 5 minutes);
         at $5-7/s the rule won only 50% (10 trades). Both found after looking at the results, so the
         filtered bot runs beside the unfiltered one on the same rounds to see if it really helps.
STOP     (optional, third paper bot "LATE-SL", user's go-ahead 2026-12-01, fixed before testing)
         stop_bid=0.20: sell all at the bid as soon as our side's best bid is 20c or less; otherwise hold.
         On 308 recorded trades (Nov 28 - Dec 1, research/pm5m_late_stoploss_test.py) it made +$83 vs +$53
         holding: stops sold at ~16c while only 12% of those trades came back to win. A 50c stop lost -$95
         (winners dip too). It helped only in 12-24 UTC, and 20c was picked after looking, so LATE-SL runs
         unfiltered beside LATE on the same rounds; the stop is the only difference.
COIN     (optional, "ETH-LATE", user's go-ahead 2026-12-01) coin="ETH": the same rule on ETH's 5-minute rounds.
         The rule was picked on BTC only; on the same 4 recorded days ETH made +$75 holding (304 trades, won 74%
         at ~71c) vs BTC +$53, SOL +$14, XRP -$76. ETH moves with BTC, so this is not fully separate proof:
         the paper bot checks it on new rounds. Plain rule (no filter, no stop) so it compares with LATE.
         "ETH-LATE-SL" adds the 20c stop (on those days ETH +$92 with it vs +$75 holding) beside ETH-LATE.
         FEE (2026-12-01): ETH 5m rounds charge taker rate 0.01, not BTC's 0.05 (Polymarket's fee table and every
         recorded round's feeSchedule). With the real fee the same days give ETH +$111 holding, +$135 with the stop.
CANDLE   (optional, "LATE-C", user's idea 2026-12-02, limits fixed before looking at the results)
         candle_filter=True: skip when the last complete 1-minute BTC candle before the buy is tiny (body under
         0.5x the median 1-minute body of the previous hour) or mostly wick (over 60% of its range: indecision).
         On 340 recorded trades (Nov 28 - Dec 2, scratchpad candle_test.py) the kept trades made +$126 (76% won)
         vs +$44 for all; skipped ones -$82, but most of that on Dec 1. Counting dojis over 3 minutes showed
         nothing, and a candle pointing our way did not help. Runs beside LATE on the same rounds.
"""
import collections
import math
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from . import volume_probe
from .trend_15m import Trend15mBot, fee


class LateFavBot(Trend15mBot):
    ROUND_S = 300
    TF = "5m"
    TAG = "LATE"
    LOG_CAT = "5M_LATE"

    def __init__(self, analyzer, activity_callback=None, *, stake: float = 10.0, bankroll: float = 200.0,
                 fav_min: float = 0.60, fav_max: float = 0.80, window_start: int = 120, window_end: int = 90,
                 enabled: bool = True, auto_start: bool = True, skip_hours: Optional[Tuple[int, int]] = None,
                 max_speed: Optional[float] = None, stop_bid: Optional[float] = None, tag: str = "LATE",
                 log_cat: str = "5M_LATE", coin: str = "BTC", candle_filter: bool = False):
        self.TAG, self.LOG_CAT = tag, log_cat
        self.coin = coin.upper()
        self.FEE_RATE = 0.05 if self.coin == "BTC" else 0.01   # Polymarket: BTC 5m 0.05, ETH/SOL/XRP 5m 0.01
        self.stop_bid = stop_bid
        self.skip_hours, self.max_speed = skip_hours, max_speed
        self._ticks = collections.deque(maxlen=400)           # (time, BTC price), about one a second
        self.candle_filter = candle_filter
        self._candles: "collections.OrderedDict[int, list]" = collections.OrderedDict()   # minute -> [o, h, l, c]
        super().__init__(analyzer, activity_callback, stake=stake, bankroll=bankroll, min_price=fav_min,
                         max_price=fav_max, entry_seconds=self.ROUND_S - window_start,
                         latest_entry_seconds=self.ROUND_S - window_end, half_at=None, rest_at=None,
                         single_tp=None, late_exit_seconds=None, limit_exits=False, day_target=None,
                         enabled=enabled, auto_start=auto_start)
        self.window_start, self.window_end = window_start, window_end

    # ---------------------------------------------------------------- BTC speed
    def _sample(self, now: float):
        feed = getattr(self.analyzer, "feed", None)
        if feed is None:
            return
        try:
            if hasattr(feed, "is_warm") and not feed.is_warm(self.coin):
                return
            px = float(feed.get_price(self.coin))
        except Exception:
            return
        if px > 0 and (not self._ticks or now - self._ticks[-1][0] >= 0.5):
            self._ticks.append((now, px))
        if px > 0 and self.candle_filter:
            self._add_candle(now, px)

    # ---------------------------------------------------------------- 1-minute candles
    def _add_candle(self, now: float, px: float):
        m = int(now) // 60
        c = self._candles.get(m)
        if c is None:
            self._candles[m] = [px, px, px, px]
            while len(self._candles) > 120:
                self._candles.popitem(last=False)
        else:
            c[1], c[2], c[3] = max(c[1], px), min(c[2], px), px

    def candle_info(self, r: int) -> Optional[Dict[str, float]]:
        """The last complete 1-minute candle before the buy (minute 3 of the round, 120-180 s): body vs the median
        1-minute body of the previous hour, and how much of its range is wick. None without enough history
        (needs 30 minutes of candles after a restart)."""
        m = r // 60
        last = self._candles.get(m + 2)
        bodies = [abs(c[3] - c[0]) for k, c in self._candles.items() if m - 60 <= k < m]
        if last is None or len(bodies) < 30:
            return None
        bodies.sort()
        med = bodies[len(bodies) // 2]
        o, h, l, c = last
        body, rng = abs(c - o), h - l
        return {"rel": body / med if med > 0 else 0.0, "wick": (1 - body / rng) if rng > 0 else 1.0,
                "body": round(body, 2), "usual": round(med, 2)}

    def start(self):
        """The web server starts the loop; only then does each trade also record Binance volume (tests never do)."""
        self.record_volume = True
        return super().start()

    def _record_volume(self, now: float, round_ts: Optional[int] = None):
        """Binance 1-minute volume at the buy, filled into the trade's snapshot in the background
        (crypto_5m/volume_probe.py; recorded only, no rule uses it)."""
        t = self.active
        if t is None or not getattr(self, "record_volume", False):
            return
        t["snapshot"]["volume"] = None
        volume_probe.record_async(t["snapshot"], self.coin, now, round_ts)

    def _market(self, round_ts: int) -> Dict[str, Any]:
        try:
            return self.analyzer.fetch_polymarket_market(self.coin, round_ts, timeframe=self.TF) or {}
        except Exception:
            return {}

    def _run_reviews(self, now: float):
        if self.coin == "BTC":                               # the trade review reads BTC candles only
            super()._run_reviews(now)

    @staticmethod
    def _rms_1s(series, start: float) -> Optional[float]:
        """RMS of the moves between prices taken one second apart (the first point at least 1 s after the previous
        one, as research/pm5m_fair_value_test.py measured it); None with under 100 points."""
        pts, nxt = [], start
        for t, p in series:
            if t >= nxt:
                pts.append(p)
                nxt = t + 1
        if len(pts) < 100:
            return None
        d = [b - a for a, b in zip(pts, pts[1:])]
        return math.sqrt(sum(x * x for x in d) / len(d))

    def btc_speed(self, now: float) -> Optional[float]:
        """RMS of the 1-second BTC moves over the last 5 minutes ($ per second); None with under 100 s of data.
        Uses the Chainlink stream's own timestamps (PolyBolt, one point a second), so every server gets the same
        number. Dec 2 2026: from the bot's own price polls it read $7.7/s on the Mac (ticks every 1-3 s), $5.1/s
        online and $3.2/s from the recorder at the same moment, and the two servers bought/skipped different rounds.
        Chainlink read 0.83-0.97x the recorder's Binance speed, so the $5 limit keeps its meaning. Falls back to
        the bot's own polls when the Chainlink stream is not live."""
        feed = getattr(self.analyzer, "feed", None)
        series = []
        if feed is not None and hasattr(feed, "get_oracle_series"):
            try:
                series = feed.get_oracle_series(self.coin, now - 300) or []
            except Exception:
                series = []
        if isinstance(series, list) and len(series) >= 100:
            v = self._rms_1s([x for x in series if x[0] <= now], now - 300)
            if v is not None:
                self._speed_src = "chainlink"
                return v
        self._speed_src = "own polls"
        pts, nxt = [], now - 300
        for t, p in self._ticks:
            if t >= nxt:
                pts.append(p)
                nxt = t + 1
        if len(pts) < 100:
            return None
        d = [b - a for a, b in zip(pts, pts[1:])]
        return math.sqrt(sum(x * x for x in d) / len(d))

    def tick(self, now: Optional[float] = None):
        now = time.time() if now is None else now
        if self.max_speed is not None or self.candle_filter:
            self._sample(now)
        super().tick(now)

    def resume_ts(self, now: float) -> Optional[int]:
        """While the US-hours skip is on: when trading starts again (Unix seconds, UTC); else None."""
        if not self.skip_hours:
            return None
        a, b = self.skip_hours
        day = int(now) // 86400 * 86400
        h = (int(now) - day) // 3600
        if not a <= h < b:
            return None
        return day + b * 3600                                # b = 24 is the next 00:00 UTC

    def _filter_skip(self, r: int, now: float) -> Optional[str]:
        """Why the filter skips this round (None = trade it)."""
        if self.skip_hours:
            h = datetime.fromtimestamp(r, timezone.utc).hour
            a, b = self.skip_hours
            if a <= h < b:
                return f"US hours ({a:02d}:00-{b % 24:02d}:00 UTC): BTC swings too much late in the round."
        if self.max_speed is not None:
            sp = self.btc_speed(now)
            if sp is None:
                return "BTC speed not known yet (needs 100 s of prices after a restart)."
            if sp >= self.max_speed:
                return f"BTC is fast: ${sp:.1f} a second (limit ${self.max_speed:g}); a late lead can vanish."
        if self.candle_filter:
            ci = self.candle_info(r)
            if ci is None:
                return "Candle history not ready yet (needs 30 minutes of prices after a restart)."
            if ci["rel"] < 0.5:
                return (f"Last 1-minute candle is tiny (${ci['body']:,.0f} body vs ${ci['usual']:,.0f} usual, "
                        f"{ci['rel']:.2f}x): the move has stalled.")
            if ci["wick"] > 0.6:
                return f"Last 1-minute candle is mostly wick ({ci['wick'] * 100:.0f}% of its range): indecision."
        return None

    def _maybe_enter(self, now: float):
        r = int(now) // self.ROUND_S * self.ROUND_S
        if r in self.decided_rounds or now < r + self.entry_seconds:
            return
        if now > r + self.latest_entry_seconds:              # window over (or joined late): skip this round
            self.decided_rounds.add(r)
            return
        m = self._market(r)
        if not m.get("found") or m.get("price_source") != "clob":
            return
        why_skip = self._filter_skip(r, now)
        if why_skip:
            self.decided_rounds.add(r)
            self._log(f"{self.TAG}: skip round (filter)", why_skip)
            return
        side, px = None, None
        for s_, key in (("UP", "price_up"), ("DOWN", "price_down")):
            try:
                p = round(float(m[key]), 3)
            except (KeyError, TypeError, ValueError):
                continue
            if self.min_price <= p <= self.max_price:
                side, px = s_, p
        if side is None:
            if now >= r + self.latest_entry_seconds - 1:      # last second of the window: log the skip once
                self.decided_rounds.add(r)
                self._log(f"{self.TAG}: skip round (no favourite at {self.min_price * 100:.0f}-{self.max_price * 100:.0f}c)",
                          f"UP {float(m.get('price_up') or 0) * 100:.0f}c / DOWN {float(m.get('price_down') or 0) * 100:.0f}c "
                          f"between {self.window_start} and {self.window_end} s before the close.")
            return                                           # keep looking until the window ends
        self.decided_rounds.add(r)
        if len(self.decided_rounds) > 50:
            self.decided_rounds.discard(min(self.decided_rounds))
        shares = self.stake / px
        commission = fee(shares, px, self.FEE_RATE)
        if self.stake + commission > self.balance:
            self._log(f"{self.TAG}: not enough paper balance", f"Need ${self.stake + commission:.2f}, have ${self.balance:.2f}.",
                      "warning")
            return
        left = int(r + self.ROUND_S - now)
        speed = self.btc_speed(now)
        self.balance -= self.stake + commission
        self.fees_paid += commission
        self.active = {"round_ts": r, "side": side, "entry": px, "shares": shares, "cost": self.stake,
                       "commission": commission, "half_sold": False, "banked": 0.0,
                       "opened": datetime.now(timezone.utc).isoformat(), "notes": [], "market": None,
                       "snapshot": {"shares": shares, "cost": self.stake, "commission": commission,
                                    "btc_speed": None if speed is None else round(speed, 2),
                                    "candle": self.candle_info(r) if self.candle_filter else None},
                       "why": f"{left} s before the close the market favoured {side} at {px * 100:.0f}c "
                              f"(the rule buys the favourite at {self.min_price * 100:.0f}-{self.max_price * 100:.0f}c "
                              f"with {self.window_start}-{self.window_end} s left) and holds to the result."}
        self._log(f"{self.TAG}: BUY {side} @ {px * 100:.0f}c (${self.stake:g})",
                  f"{left} s left; {shares:.2f} shares, fee ${commission:.3f}. Held to the result.", "accent")
        self._record_volume(now)

    def _manage(self, now: float):
        t = self.active
        if self.stop_bid is not None and now < t["round_ts"] + self.ROUND_S:
            m = self._market(t["round_ts"])
            if m.get("found") and m.get("price_source") == "clob":
                try:
                    bid = float(m["bid_up"] if t["side"] == "UP" else m["bid_down"])
                except (KeyError, TypeError, ValueError):
                    bid = 0.0
                if 0 < bid <= self.stop_bid:
                    t["last_bid"] = bid
                    left = int(t["round_ts"] + self.ROUND_S - now)
                    pnl = self._sell(t["shares"], bid, f"stop loss: bid fell to {bid * 100:.0f}c with {left} s left "
                                                       f"(stop {self.stop_bid * 100:.0f}c)")
                    self._log(f"{self.TAG}: STOP LOSS {t['side']} @ {bid * 100:.0f}c ({pnl:+.2f}$)",
                              f"Our side's bid fell to {bid * 100:.0f}c with {left} s left; sold instead of holding.",
                              "warning")
                    self._close("stop loss", bid)
                    return
        super()._manage(now)

    def get_state(self) -> Dict[str, Any]:
        st = super().get_state()
        st["rule"] = {"fav_min": self.min_price, "fav_max": self.max_price, "window_start": self.window_start,
                      "window_end": self.window_end, "hold_to_close": True,
                      "skip_hours": list(self.skip_hours) if self.skip_hours else None, "max_speed": self.max_speed,
                      "stop_bid": self.stop_bid, "candle_filter": self.candle_filter}
        st["tag"] = self.TAG
        st["coin"] = self.coin
        st["fee_rate"] = self.FEE_RATE
        if self.coin != "BTC":                               # the base state shows the BTC price
            st["spot"], st["spot_source"] = None, None
            try:
                o = self.analyzer.feed.get_oracle_analysis(self.coin)   # Chainlink when PolyBolt is live
                st["spot"], st["spot_source"] = float(o["spot"]), o.get("source")
            except Exception:
                try:
                    st["spot"], st["spot_source"] = float(self.analyzer.feed.get_price(self.coin)), "binance"
                except Exception:
                    pass
        st["resume_ts"] = self.resume_ts(time.time())
        st["btc_speed"] = None if self.max_speed is None else (lambda v: None if v is None else round(v, 2))(
            self.btc_speed(self.last_tick or 0))
        st["btc_speed_source"] = getattr(self, "_speed_src", None) if self.max_speed is not None else None
        st["history"] = st["history"][:15]
        return st
