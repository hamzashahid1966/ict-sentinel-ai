"""
The user's day plan for the local trend bots (5-minute and 15-minute), 2026-11-28.

  DAY        A trading day starts at 00:00 UTC (03:00 on the user's computer, UTC+3; the user's choice). Once the day's profit reaches
             `target` ($20), the bot takes no new trades until the next day starts (the trade that crosses $20
             usually lands the day at about $20-25).
  LOSS STOP  Once the day's result is down `loss_limit` dollars or more (-$30, the user's choice 2026-11-28), the
             bot also stops until the next day. Backtest (research/pm_loss_stop_test.py): it cut the average day
             from -$20.5 to -$2.2 (5M) and -$11.9 to +$0.4 (15M) and the worst day from about -$190 / -$270 to
             -$39 / -$48, but only by trading less: the trades it skipped were not reliably worse than random ones
             (p = 0.08-0.75), so it protects the balance; it does not make the rule profitable.
  COOL-DOWN  After `streak` (3) winning trades in a row, or 3 losing trades in a row, the bot sits out
             `watch_rounds` (3) rounds and watches. After that it trades again only when the market check
             points the same way as the trade. The streak then starts again from 0. The new day (00:00 UTC) resets it all.
  MARKET     Before every trade the bot reads BTC's 1-minute candles: the move over the last `minutes`
             (15 for 5M, 60 for 15M) says Bullish / Bearish / Sideways, with how many candles were green or
             red. Every trade records it. It decides only whether to trade again after a cool-down.
  REVIEW     After a round ends, each trade gets a review: where the round closed (UP = green candle, DOWN =
             red), BTC's open and close, how many 1-minute candles went our way, and whether selling early
             helped or cost money compared with holding to the result.

Backtest before building (research/pm_day_guard_test.py, minute prices over 45 days for 5M and 60 days for 15M):
the day plan reached +$20 on about half the days, but every trade still lost money on average (-$0.6 per $10
trade on 5M, -$0.9 per $20 trade on 15M). Trading less only means losing less. Using the market check as a
filter on every trade made each trade a little worse, because Polymarket's price already includes the trend.
"""

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

BINANCE = "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m"
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60"
Candle = Tuple[int, float, float]                    # (open time, open, close)

_cache: Dict[Tuple[int, int], Tuple[float, List[Candle]]] = {}
_cache_lock = threading.Lock()


def _get_json(url: str, timeout: float = 4.0):
    req = urllib.request.Request(url, headers={"User-Agent": "trend-bot"})
    with urllib.request.urlopen(req, timeout=timeout) as f:
        return json.loads(f.read())


def fetch_candles(start_ts: int, end_ts: int) -> List[Candle]:
    """BTC 1-minute candles opening in [start_ts, end_ts): Binance BTCUSDT, else Coinbase BTC-USD. Cached ~20 s."""
    key = (int(start_ts), int(end_ts))
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < 20:
            return hit[1]
    out: List[Candle] = []
    try:
        rows = _get_json(f"{BINANCE}&startTime={int(start_ts) * 1000}&endTime={int(end_ts) * 1000 - 1}&limit=1000")
        out = [(int(r[0]) // 1000, float(r[1]), float(r[4])) for r in rows]
    except Exception:
        out = []
    if not out:
        try:
            s = datetime.fromtimestamp(max(start_ts, end_ts - 300 * 60), timezone.utc).isoformat()
            e = datetime.fromtimestamp(end_ts, timezone.utc).isoformat()
            rows = _get_json(f"{COINBASE}&start={s}&end={e}")
            out = sorted((int(r[0]), float(r[3]), float(r[4])) for r in rows if start_ts <= int(r[0]) < end_ts)
        except Exception:
            out = []
    with _cache_lock:
        _cache[key] = (time.time(), out)
        if len(_cache) > 40:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
    return out


def market_check(side: str, minutes: int, now: Optional[float] = None,
                 candles: Optional[List[Candle]] = None) -> Dict[str, Any]:
    """BTC's trend over the last `minutes` closed 1-minute candles, and whether it points our way (side)."""
    now = time.time() if now is None else now
    end = int(now) // 60 * 60                                   # candles that have closed
    if candles is None:
        candles = fetch_candles(end - 60 * (minutes + 360), end)
    c = [x for x in candles if x[0] + 60 <= now]
    if len(c) < minutes:
        return {"ok": False, "trend": "Unknown", "agrees": False, "against": False, "minutes": minutes,
                "text": "Market check: no BTC candles (Binance and Coinbase did not answer)."}
    last = c[-minutes:]
    move = last[-1][2] - last[0][1]
    moves = [abs(c[i + minutes - 1][2] - c[i][1]) for i in range(len(c) - minutes + 1)]
    thr = 0.5 * median(moves)                                   # "sideways" band: half the usual move
    trend = "Bullish" if move > thr else "Bearish" if move < -thr else "Sideways"
    green = sum(1 for _, o, cl in last if cl > o)
    red = sum(1 for _, o, cl in last if cl < o)
    ours, theirs = ("Bullish", "Bearish") if side == "UP" else ("Bearish", "Bullish")
    agrees, against = trend == ours, trend == theirs
    word = "agrees with" if agrees else "is against" if against else "is neutral for"
    text = (f"BTC {trend}: {'+' if move >= 0 else '-'}${abs(move):,.0f} over the last {minutes} min "
            f"({green} green, {red} red candles; sideways = within ±${thr:,.0f}). It {word} a {side} trade.")
    return {"ok": True, "trend": trend, "move": round(move, 2), "threshold": round(thr, 2), "green": green,
            "red": red, "minutes": minutes, "agrees": agrees, "against": against, "price": last[-1][2], "text": text}


def review_trade(side: str, round_ts: int, round_len: int, winner: Optional[str], pnl: float,
                 snapshot: Dict[str, float], sold_early: bool, market: Optional[Dict[str, Any]] = None,
                 candles: Optional[List[Candle]] = None) -> Dict[str, Any]:
    """Where the round closed and why the trade won or lost (after the round has ended)."""
    if candles is None:
        candles = fetch_candles(round_ts, round_ts + round_len)
    c = [x for x in candles if round_ts <= x[0] < round_ts + round_len]
    up = side == "UP"
    favor = sum(1 for _, o, cl in c if (cl > o if up else cl < o))
    against = sum(1 for _, o, cl in c if (cl < o if up else cl > o))
    out: Dict[str, Any] = {"result": winner, "color": None if winner is None else ("green" if winner == "UP" else "red"),
                           "candles_total": len(c), "candles_favor": favor, "candles_against": against,
                           "btc_open": c[0][1] if c else None, "btc_close": c[-1][2] if c else None}
    where = (f"The round closed {winner} ({'green' if winner == 'UP' else 'red'} candle)" if winner
             else "The round's result is not known yet")
    if c:
        d = c[-1][2] - c[0][1]
        where += f": BTC ${c[0][1]:,.0f} → ${c[-1][2]:,.0f} ({'+' if d >= 0 else '-'}${abs(d):,.0f})"
        where += f". {favor} of {len(c)} one-minute candles went our way ({side}), {against} against."
    else:
        where += "."
    out["text"] = where
    lines: List[str] = []
    if winner:
        shares0, cost0, fee0 = snapshot.get("shares", 0.0), snapshot.get("cost", 0.0), snapshot.get("commission", 0.0)
        hold = shares0 * (1.0 if winner == side else 0.0) - cost0 - fee0
        diff = pnl - hold
        out["hold_pnl"], out["sell_effect"] = round(hold, 2), round(diff, 2)
        if winner == side:
            lines.append(f"Right direction: the round closed {winner}, our side.")
            if sold_early and diff < -0.005:
                lines.append(f"We sold before the end for {pnl:+.2f}$. Holding to the result would have made "
                             f"{hold:+.2f}$, so selling early left ${-diff:.2f} on the table.")
            elif sold_early:
                lines.append(f"We sold before the end for {pnl:+.2f}$, about what holding would have made.")
            else:
                lines.append("We held to the result: each share paid $1.")
        else:
            lines.append(f"Wrong direction: the round closed {winner}, against our {side}.")
            if sold_early and diff > 0.005:
                lines.append(f"Selling before the end saved ${diff:.2f}: holding to the result would have lost "
                             f"{hold:+.2f}$; we ended at {pnl:+.2f}$.")
            else:
                lines.append("We held to the result: the shares paid $0.")
        if c:
            if favor > against:
                lines.append(f"BTC mostly moved our way inside the round ({favor} of {len(c)} candles).")
            elif against > favor:
                lines.append(f"BTC mostly moved against us inside the round ({against} of {len(c)} candles).")
            else:
                lines.append("BTC went back and forth inside the round.")
    if market and market.get("ok"):
        if market.get("against"):
            lines.append(f"Before the trade the market check was {market['trend']}: against this trade.")
        elif market.get("agrees"):
            lines.append(f"Before the trade the market check was {market['trend']}: it agreed with this trade.")
        else:
            lines.append(f"Before the trade the market check was {market['trend']}: no clear trend.")
    out["verdict"] = lines
    return out


class DayGuard:
    """Daily profit target and win/loss-streak cool-downs for one bot."""

    def __init__(self, round_seconds: int, target: float = 20.0, streak: int = 3, watch_rounds: int = 3,
                 enabled: bool = True, loss_limit: Optional[float] = 30.0, win_cooldown: bool = False,
                 per_day: bool = True):
        self.round_seconds, self.target, self.streak, self.watch_rounds = round_seconds, target, streak, watch_rounds
        # Cool down after `streak` wins in a row too? Off (user's choice 2026-11-29): only losing streaks cool
        # down; winning runs keep trading until the day target.
        self.win_cooldown = win_cooldown
        self.loss_limit = loss_limit                     # stop for the day at -loss_limit dollars (None = never)
        self.enabled = enabled
        # per_day=True: the plan starts again at 00:00 UTC. per_day=False (the bots, user's choice 2026-11-30):
        # it counts from the last reset (Flatten & Reset) and never rolls over by itself, so +$25 means +$25 on
        # the balance and a loss carried over has to be won back before the target stops the bot.
        self.per_day = per_day
        self.started: float = time.time()
        self.day: Optional[str] = None
        self.path: Optional[str] = None                  # set by attach(): the day survives a restart
        self._new_day(time.time())

    _SAVED = ("day", "day_pnl", "trades", "won", "lost", "win_streak", "loss_streak", "target_hit", "loss_hit",
              "watch_until", "need_agree", "cool_reason", "started")

    def attach(self, path: str):
        """Keep today's numbers in a file: load them if the file is from today, save after every change."""
        self.path = path
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and (not self.per_day or data.get("day") == self._day_key(time.time())):
            for k in self._SAVED:
                if k in data:
                    setattr(self, k, data[k])
        self._save()

    def _save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({k: getattr(self, k) for k in self._SAVED}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    @staticmethod
    def _day_key(now: float) -> str:
        return datetime.fromtimestamp(now, timezone.utc).date().isoformat()   # day = 00:00 to 24:00 UTC

    def _new_day(self, now: float):
        self.day = self._day_key(now)
        self.started = now
        self.day_pnl, self.trades, self.won, self.lost = 0.0, 0, 0, 0
        self.win_streak = self.loss_streak = 0
        self.target_hit = False
        self.loss_hit = False
        self.watch_until = 0
        self.need_agree = False
        self.cool_reason = ""
        if getattr(self, "path", None):
            self._save()

    def _until(self) -> str:
        return "until the new day (00:00 UTC)" if self.per_day else "until you press Flatten & Reset"

    def _span(self) -> str:
        return "today" if self.per_day else "since reset"

    def _roll(self, now: float):
        if self.per_day and self._day_key(now) != self.day:
            self._new_day(now)

    def blocked(self, now: float, round_ts: int) -> Optional[str]:
        """Why this round may not be traded (day target / cool-down), or None."""
        self._roll(now)
        if not self.enabled:
            return None
        if self.target_hit:
            return (f"Target reached: {self.day_pnl:+.2f}$ {self._span()} (target ${self.target:g}). "
                    f"No new trades {self._until()}.")
        if self.loss_hit:
            return (f"Loss stop: {self.day_pnl:+.2f}$ {self._span()} (stop at -${self.loss_limit:g}). "
                    f"No new trades {self._until()}.")
        if round_ts < self.watch_until:
            left = max(1, (self.watch_until - round_ts) // self.round_seconds)
            return f"Cooling down after {self.cool_reason}: watching the market, {left} round(s) left."
        return None

    def resumed(self):
        """A trade was taken after a cool-down (the market agreed)."""
        self.need_agree = False
        self._save()

    def record(self, pnl: float, now: float, round_ts: int) -> Optional[str]:
        """Book a closed trade. Returns a message when the day target or a cool-down starts."""
        self._roll(now)
        try:
            return self._record(pnl, round_ts)
        finally:
            self._save()

    def _record(self, pnl: float, round_ts: int) -> Optional[str]:
        self.day_pnl = round(self.day_pnl + pnl, 4)
        self.trades += 1
        if pnl > 0:
            self.won += 1
            self.win_streak, self.loss_streak = self.win_streak + 1, 0
        else:
            self.lost += 1
            self.win_streak, self.loss_streak = 0, self.loss_streak + 1
        if not self.enabled:
            return None
        msg = None
        hot = self.win_cooldown and self.win_streak >= self.streak
        if hot or self.loss_streak >= self.streak:
            self.cool_reason = f"{self.streak} wins in a row" if hot else f"{self.streak} losses in a row"
            self.watch_until = round_ts + self.round_seconds * (self.watch_rounds + 1)
            self.need_agree = True
            self.win_streak = self.loss_streak = 0
            msg = (f"Cooling down after {self.cool_reason}: watching {self.watch_rounds} rounds, then trading "
                   f"again only when the BTC trend agrees with the trade.")
        if self.day_pnl >= self.target and not self.target_hit:
            self.target_hit = True
            msg = f"Target reached: {self.day_pnl:+.2f}$ {self._span()}. No new trades {self._until()}."
        if self.loss_limit is not None and self.day_pnl <= -self.loss_limit and not self.loss_hit:
            self.loss_hit = True
            msg = f"Loss stop: {self.day_pnl:+.2f}$ {self._span()}. No new trades {self._until()}."
        return msg

    def correct(self, old_pnl: float, new_pnl: float, round_ts: int) -> Optional[str]:
        """A trade booked earlier was corrected to its official result. Fixes the day's P&L and win/loss count
        and re-checks the target and loss stop (a stop that only a wrong result triggered is lifted). Streaks are
        left as they are. Ignored when the trade belongs to an earlier day."""
        self._roll(time.time())
        if (self.per_day and self._day_key(round_ts) != self.day) or (not self.per_day and round_ts < self.started - 3600):
            return None
        try:
            return self._correct(old_pnl, new_pnl)
        finally:
            self._save()

    def _correct(self, old_pnl: float, new_pnl: float) -> Optional[str]:
        self.day_pnl = round(self.day_pnl - old_pnl + new_pnl, 4)
        if (old_pnl > 0) != (new_pnl > 0):
            if new_pnl > 0:
                self.won, self.lost = self.won + 1, max(0, self.lost - 1)
            else:
                self.won, self.lost = max(0, self.won - 1), self.lost + 1
        was_target, was_loss = self.target_hit, self.loss_hit
        self.target_hit = self.day_pnl >= self.target
        self.loss_hit = self.loss_limit is not None and self.day_pnl <= -self.loss_limit
        if not self.enabled:
            return None
        if self.target_hit and not was_target:
            return f"Target reached: {self.day_pnl:+.2f}$ {self._span()}. No new trades {self._until()}."
        if self.loss_hit and not was_loss:
            return f"Loss stop: {self.day_pnl:+.2f}$ {self._span()}. No new trades {self._until()}."
        if was_target and not self.target_hit or was_loss and not self.loss_hit:
            return f"Day plan back to trading: corrected day P&L {self.day_pnl:+.2f}$."
        return None

    def state(self, now: Optional[float] = None, current_round: Optional[int] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        self._roll(now)
        cur = current_round if current_round is not None else int(now) // self.round_seconds * self.round_seconds
        if not self.enabled:
            status, text = "off", "Day plan off."
        elif self.target_hit:
            status, text = "target", f"Target reached ({self.day_pnl:+.2f}$). Resting {self._until()}."
        elif self.loss_hit:
            status, text = "loss", f"Loss stop hit ({self.day_pnl:+.2f}$). Resting {self._until()}."
        elif cur < self.watch_until:
            left = max(1, (self.watch_until - cur) // self.round_seconds)
            status, text = "cooling", f"Cooling down after {self.cool_reason}: {left} round(s) left to watch."
        elif self.need_agree:
            status, text = "waiting", "Cool-down over: next trade only when the BTC trend agrees."
        else:
            status, text = "trading", "Trading."
        midnight = (datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                    + timedelta(days=1))
        return {"enabled": self.enabled, "day": self.day, "day_pnl": round(self.day_pnl, 2), "target": self.target,
                "loss_limit": self.loss_limit,
                "trades": self.trades, "won": self.won, "lost": self.lost, "win_streak": self.win_streak,
                "loss_streak": self.loss_streak, "streak_limit": self.streak, "watch_rounds": self.watch_rounds,
                "status": status, "text": text, "next_day_ts": int(midnight.timestamp()),
                "per_day": self.per_day, "started": int(self.started),
                "watch_until": self.watch_until}
