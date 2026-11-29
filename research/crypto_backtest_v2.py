"""
Crypto Sentinel V2 research backtest (spec: Crypto_Sentinel_V2_Development_Specification, 2026-11-28).

Builds on research/crypto_backtest.py (the pre-registered baseline simulator: same data store, candle
building, pessimistic intrabar ordering, fees, slippage, quarantine, pacing and random-direction control)
and adds what the V2 protocol asks for:

  * named, versioned experiments (engine isolation, zero-fee diagnostic, exit variants, the V2 candidate
    profile), each with a config hash, dataset hash and run id;
  * Engine A stage counts (sweep / MSS / FVG / retrace / invalidated / confirmed) from the instrumented engine;
  * per-trade export: signal id, engine, regime, session, BTC trend, direction, fills, initial risk, fees,
    slippage, MFE / MAE in R, time to each R threshold and to the stop, exit reason;
  * excursion table: fraction of trades reaching 0.5R / 1R / 1.5R / 2R / 3R before the initial stop within
    a fixed horizon, independent of the exit rule that was used;
  * gross and net P&L by engine, coin, month, regime, session, direction and exit;
  * a chronological split (first half / second half of the data) for every experiment, and the same
    20 random-direction controls as the baseline.

Not modelled (reported as limitations, not hidden): funding (holds are short), maker fills / queue
position, order-flow and open-interest features (no timestamped history on disk), latency beyond
"fill at the next 1-minute open".

Research only: reads real_data/market_history.db, places no orders, changes no production setting.

Usage:
  python3 -m research.crypto_backtest_v2 --list
  python3 -m research.crypto_backtest_v2 --experiment baseline_v1            # 12 coins, 183 days
  python3 -m research.crypto_backtest_v2 --experiment candidate_v2 --days 30 --coins BTC,ETH,SOL
  python3 -m research.crypto_backtest_v2 --summary                           # table over finished runs
Outputs: research/out/crypto_v2/<experiment>.{txt,json} and <experiment>_trades.csv
"""

import argparse
import csv
import hashlib
import json
import math
import os
import random
import statistics
import sys
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CRYPTO_EXECUTION_MODE", "REAL_DATA_PAPER")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from research.crypto_backtest import (  # noqa: E402
    CoinData, load_coin, btc_trend, Quarantine, summarize, max_drawdown, DEFAULT_DB,
)
from crypto_sentinel import risk_engine as risk_mod  # noqa: E402
from crypto_sentinel.config import (  # noqa: E402
    STRATEGY_PROFILES, TAKER_FEE_PCT, DEFAULT_SLIPPAGE_PCT, STAGNATION_TIMEOUT_SECONDS, TRUE_FEE_BUFFER_PCT,
    OPPORTUNITY_SWAP_MIN_SCORE, TOP_50_UNIVERSE, REAL_PRIME_SYMBOLS, INITIAL_CAPITAL,
    profile_t1_fraction, profile_max_positions,
)
from crypto_sentinel.models import CryptoAccount, CryptoPosition  # noqa: E402
from crypto_sentinel.engines.ict_engine import ICTLiquidityEngine, ICTLiquidityEngineV1  # noqa: E402
from crypto_sentinel.engines.momentum_engine import MomentumEngine  # noqa: E402
from crypto_sentinel.engines.liquidation_engine import LiquidationEngine  # noqa: E402
from crypto_sentinel.arbitration import SignalArbitrationEngine  # noqa: E402

OUT_DIR = os.path.join(ROOT, "research", "out", "crypto_v2")
SECTOR = {u["symbol"]: u["sector"] for u in TOP_50_UNIVERSE}
R_THRESHOLDS = (0.5, 1.0, 1.5, 2.0, 3.0)


# ── experiment definition ────────────────────────────────────────────────────

@dataclass
class Params:
    name: str
    note: str = ""
    profile: str = "FAST_SCALPER"      # account.strategy_profile seen by CryptoRiskEngine (risk %, cap, DD, max positions)
    engines: str = "ABC"               # which engines may signal
    engine_a: str = "v2"               # "v1" (original, zero-trade) or "v2" (debugged)
    fee_pct: float = TAKER_FEE_PCT     # per side, % of notional
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT
    exit_mode: str = "double_tap"      # "double_tap" (T1 partial, stop to entry, T2) or "fixed" (one target, full size)
    t1_r: Optional[float] = None       # overrides of the profile's exit numbers (None = profile value)
    t2_r: Optional[float] = None
    t1_fraction: Optional[float] = None
    max_positions: Optional[int] = None
    stagnation: bool = True            # 45-minute fee-breakeven stop
    swap: bool = True                  # stagnant-trade swap for an 88%+ setup
    daily_reset: bool = True           # daily loss lock resets at 00:00 UTC
    horizon_min: int = 240             # excursion horizon after entry

    def resolved(self) -> Dict:
        prof = STRATEGY_PROFILES[self.profile]
        return {
            "t1_r": self.t1_r if self.t1_r is not None else prof["target_1_r"],
            "t2_r": self.t2_r if self.t2_r is not None else prof["target_2_r"],
            "t1_fraction": self.t1_fraction if self.t1_fraction is not None else profile_t1_fraction(prof),
            "max_positions": self.max_positions if self.max_positions is not None else profile_max_positions(prof),
            "max_dd": prof["max_daily_drawdown_pct"],
            "risk_pct": prof["risk_per_trade_pct"],
            "cap": prof.get("max_dollar_risk"),
        }

    def config_hash(self) -> str:
        return hashlib.sha1(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]


def _fs(**kw) -> Params:
    return Params(**kw)


EXPERIMENTS: Dict[str, Params] = {p.name: p for p in [
    _fs(name="baseline_v1", engine_a="v1",
        note="Stage 1 reproduction of the pre-registered run: Fast Scalper, original Engine A (zero trades), B, C."),
    _fs(name="zero_fee_v1", engine_a="v1", fee_pct=0.0, slippage_pct=0.0,
        note="Diagnostic only: the baseline with no fees or slippage. Shows whether the entries have any gross edge."),
    _fs(name="a_v2_only", engines="A", note="Engine A after the debug, alone, Fast Scalper exits."),
    _fs(name="b_only", engines="B", note="Engine B alone, Fast Scalper exits."),
    _fs(name="c_only", engines="C", note="Engine C alone, Fast Scalper exits."),
    _fs(name="abc_v2", note="All three engines with the debugged Engine A, Fast Scalper exits (new combined baseline)."),
    _fs(name="abc_v2_zero_fee", fee_pct=0.0, slippage_pct=0.0, note="Diagnostic: abc_v2 with no costs."),
    _fs(name="exit_fixed_1r", exit_mode="fixed", t1_r=1.0, t2_r=1.0, note="Exit test: one full-size target at 1R."),
    _fs(name="exit_fixed_1_5r", exit_mode="fixed", t1_r=1.5, t2_r=1.5, note="Exit test: one full-size target at 1.5R."),
    _fs(name="exit_fixed_2r", exit_mode="fixed", t1_r=2.0, t2_r=2.0, note="Exit test: one full-size target at 2R."),
    _fs(name="exit_1r_2r_3070", t1_r=1.0, t2_r=2.0, t1_fraction=0.30,
        note="Exit test: the candidate's 1R/2R 30/70 exits on the baseline risk profile (isolates the exit change)."),
    _fs(name="candidate_v2", profile="V2_RESEARCH",
        note="Spec section 04 candidate: 0.25% risk capped at $4, 1R/2R 30/70, max 2 positions, 1.5% daily lock."),
    _fs(name="candidate_v2_zero_fee", profile="V2_RESEARCH", fee_pct=0.0, slippage_pct=0.0,
        note="Diagnostic: the candidate with no costs."),
    _fs(name="candidate_v2_no_stagnation", profile="V2_RESEARCH", stagnation=False, swap=False,
        note="Risk-filter ablation: the candidate without the 45-minute breakeven stop and the stagnant swap."),
]}


# ── positions and exits (parametrised copies of the baseline simulator) ──────

@dataclass
class SimPosition:
    signal_id: str
    symbol: str
    engine: str
    direction: str
    entry: float
    qty: float
    stop0: float
    stop: float
    t1: float
    t2: float
    t1_fraction: float
    entry_time: int
    risk_dollars: float
    confidence: float
    regime: str
    coin_regime: str
    session: str
    btc_trend: str
    signal_price: float
    t1_hit: bool = False
    defensive: bool = False
    stagnant: bool = False
    gross: float = 0.0
    fees: float = 0.0
    slippage_cost: float = 0.0
    exit_price: Optional[float] = None
    exit_time: Optional[int] = None
    reason: str = ""
    mfe_r: float = 0.0
    mae_r: float = 0.0
    time_to_stop_min: Optional[int] = None
    time_to_r: Dict[str, Optional[int]] = field(default_factory=dict)
    reached_r: Dict[str, bool] = field(default_factory=dict)

    @property
    def open_qty(self) -> float:
        return self.qty * (1.0 - self.t1_fraction) if self.t1_hit else self.qty

    def as_position(self) -> CryptoPosition:
        return CryptoPosition(position_id=self.signal_id, symbol=self.symbol, engine=self.engine, direction=self.direction,
                              entry_price=self.entry, quantity=self.qty, initial_stop=self.stop0, current_stop=self.stop,
                              target_1=self.t1, target_2=self.t2, t1_hit=self.t1_hit, entry_time=self.entry_time)

    @property
    def net(self) -> float:
        return self.gross - self.fees

    @property
    def net_r(self) -> float:
        return self.net / self.risk_dollars if self.risk_dollars > 0 else 0.0


def _round_px(entry: float, x: float) -> float:
    return round(x, 6 if entry < 1 else 2)


class Sim:
    """Fill, fee and exit mechanics for one parameter set."""

    def __init__(self, p: Params):
        self.p = p
        self.r = p.resolved()
        self.fee = p.fee_pct / 100.0
        self.slip = p.slippage_pct / 100.0

    def entry_fill(self, direction: str, o_next: float) -> float:
        return o_next * (1 + self.slip) if direction == "LONG" else o_next * (1 - self.slip)

    def exit_fill(self, direction: str, level: float) -> float:
        return level * (1 - self.slip) if direction == "LONG" else level * (1 + self.slip)

    def open(self, signal_id, symbol, engine, direction, fill, stop, qty, ts, risk_dollars, **meta) -> SimPosition:
        rr = abs(fill - stop)
        sgn = 1 if direction == "LONG" else -1
        frac = 1.0 if self.p.exit_mode == "fixed" else self.r["t1_fraction"]
        t1 = _round_px(fill, fill + sgn * rr * self.r["t1_r"])
        t2 = _round_px(fill, fill + sgn * rr * self.r["t2_r"])
        pos = SimPosition(signal_id, symbol, engine, direction, fill, qty, stop, stop, t1, t2, frac, ts, risk_dollars, **meta)
        pos.fees += qty * fill * self.fee
        pos.slippage_cost += qty * abs(fill - meta["signal_price"]) if self.slip else 0.0
        return pos

    def book(self, p: SimPosition, qty: float, fill: float):
        move = (fill - p.entry) if p.direction == "LONG" else (p.entry - fill)
        p.gross += move * qty
        p.fees += qty * fill * self.fee

    def process_bar(self, p: SimPosition, o, h, l, c, bar_end: int) -> Tuple[float, bool]:
        """Pessimistic: stop before targets; after T1 in the same bar the moved stop counts if the bar reached it."""
        long = p.direction == "LONG"
        adverse_hit = (lambda lvl: l <= lvl) if long else (lambda lvl: h >= lvl)
        fav_hit = (lambda lvl: h >= lvl) if long else (lambda lvl: l <= lvl)
        gap_worse = (lambda lvl: min(o, lvl)) if long else (lambda lvl: max(o, lvl))
        gap_better = (lambda lvl: max(o, lvl)) if long else (lambda lvl: min(o, lvl))
        before = p.net

        def close_all(level_px: float, reason: str):
            fill = self.exit_fill(p.direction, level_px)
            self.book(p, p.open_qty, fill)
            p.exit_price, p.exit_time, p.reason = fill, bar_end, reason

        if adverse_hit(p.stop):
            close_all(gap_worse(p.stop), "DEFENSIVE_STOP_OUT" if p.defensive else "INITIAL_STOP_LOSS")
            return p.net - before, True
        if self.p.exit_mode == "fixed":
            if fav_hit(p.t2):
                close_all(gap_better(p.t2), "TARGET_FULL_FILL")
                return p.net - before, True
        else:
            if not p.t1_hit and fav_hit(p.t1):
                part = p.qty * p.t1_fraction
                self.book(p, part, self.exit_fill(p.direction, gap_better(p.t1)))
                p.t1_hit = True
                rr = abs(p.entry - p.stop0)
                p.stop = _round_px(p.entry, p.entry + (0.05 * rr if long else -0.05 * rr))
                p.defensive = True
                if adverse_hit(p.stop):
                    close_all(p.stop, "DEFENSIVE_STOP_OUT")
                    return p.net - before, True
            if fav_hit(p.t2):
                close_all(gap_better(p.t2), "TARGET_2_FULL_FILL")
                return p.net - before, True
        if self.p.stagnation and not p.t1_hit and not p.stagnant and bar_end - p.entry_time >= STAGNATION_TIMEOUT_SECONDS:
            p.stagnant = True
            cover = _round_px(p.entry, p.entry * (1 + TRUE_FEE_BUFFER_PCT if long else 1 - TRUE_FEE_BUFFER_PCT))
            if ((c >= cover) if long else (c <= cover)) and ((cover > p.stop) if long else (cover < p.stop)):
                p.stop, p.defensive = cover, True
        return p.net - before, False


def excursion(d: CoinData, p: SimPosition, horizon_min: int):
    """MFE / MAE in R and time to each R threshold, from entry until the INITIAL stop or the horizon,
    regardless of the exit rule used. Pessimistic: a bar that reaches both counts the stop first."""
    rr = abs(p.entry - p.stop0)
    if rr <= 0:
        return
    long = p.direction == "LONG"
    mfe = mae = 0.0
    reached = {f"{t:g}R": False for t in R_THRESHOLDS}
    t_at = {f"{t:g}R": None for t in R_THRESHOLDS}
    stop_min = None
    for k in range(horizon_min):
        i = d.idx(p.entry_time + k * 60)
        if i is None:
            continue
        hi, lo = float(d.h[i]), float(d.l[i])
        fav = ((hi - p.entry) if long else (p.entry - lo)) / rr
        adv = ((p.entry - lo) if long else (hi - p.entry)) / rr
        if adv >= 1.0:
            mae = max(mae, 1.0)
            stop_min = k + 1
            break
        mae = max(mae, adv)
        mfe = max(mfe, fav)
        for t in R_THRESHOLDS:
            key = f"{t:g}R"
            if not reached[key] and fav >= t:
                reached[key], t_at[key] = True, k + 1
    p.mfe_r, p.mae_r, p.time_to_stop_min, p.reached_r, p.time_to_r = round(mfe, 3), round(mae, 3), stop_min, reached, t_at


# ── account ──────────────────────────────────────────────────────────────────

class Account:
    def __init__(self, profile: str, max_dd: float, daily_reset: bool):
        self.profile, self.max_dd, self.daily_reset = profile, max_dd, daily_reset
        self.balance = self.peak = self.day_start = INITIAL_CAPITAL
        self.day = None

    def new_time(self, ts: int):
        d = ts // 86400
        if self.day is None:
            self.day = d
        elif d != self.day and self.daily_reset:
            self.day, self.day_start = d, self.balance

    def add(self, cash: float):
        self.balance += cash
        self.peak = max(self.peak, self.balance)

    @property
    def dd_pct(self) -> float:
        return max(0.0, (self.day_start - self.balance) / self.day_start * 100.0) if self.day_start > 0 else 0.0

    def as_account(self) -> CryptoAccount:
        dd = self.dd_pct
        return CryptoAccount(balance=self.balance, peak_balance=self.peak, realized_pnl=self.balance - INITIAL_CAPITAL,
                             daily_starting_equity=self.day_start, daily_drawdown_pct=dd, is_locked=dd >= self.max_dd,
                             mode="REAL_DATA_PAPER", strategy_profile=self.profile)


def session_of(ts: int) -> str:
    h = (ts // 3600) % 24
    return "ASIA_00-08" if h < 8 else "LONDON_08-13" if h < 13 else "NY_13-21" if h < 21 else "LATE_21-24"


class _Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now


@dataclass
class Result:
    trades: List[SimPosition] = field(default_factory=list)
    equity: List[Tuple[int, float]] = field(default_factory=list)
    signals: Dict[str, int] = field(default_factory=dict)
    rejections: Dict[str, int] = field(default_factory=dict)
    locked_steps: int = 0
    stage_report: str = ""
    decisions: int = 0
    t_start: int = 0        # first decision time: the test only trades once EVERY coin has 24h + 50 H1 bars of history


# ── the backtest ─────────────────────────────────────────────────────────────

def run(p: Params, data: Dict[str, CoinData], start_ts: int, end_ts: int, verbose: bool = True) -> Result:
    sim = Sim(p)
    r = sim.r
    eng_a = ICTLiquidityEngineV1() if p.engine_a == "v1" else ICTLiquidityEngine()
    engines = {"A": eng_a, "B": MomentumEngine(), "C": LiquidationEngine()}
    arb = SignalArbitrationEngine()
    risk = risk_mod.CryptoRiskEngine()
    clock = _Clock()
    real_time = risk_mod.time
    risk_mod.time = clock
    acc, quar, res = Account(p.profile, r["max_dd"], p.daily_reset), Quarantine(), Result()
    open_pos: List[SimPosition] = []
    last_open = 0.0
    symbols = [s for s in REAL_PRIME_SYMBOLS if s in data]
    t_start = max(start_ts, max(d.t0 for d in data.values()) + 86400 + 3600 * 50)
    t_start -= t_start % 300
    res.t_start = t_start
    t0_wall = time.time()
    n_sig = 0
    try:
        for m in range(t_start, end_ts, 60):
            bar_end = m + 60
            acc.new_time(m)
            for pos in list(open_pos):
                d = data[pos.symbol]
                i = d.idx(m)
                if i is None:
                    continue
                cash, closed = sim.process_bar(pos, float(d.o[i]), float(d.h[i]), float(d.l[i]), float(d.c[i]), bar_end)
                acc.add(cash)
                if closed:
                    open_pos.remove(pos)
                    res.trades.append(pos)
                    quar.record(pos.symbol, pos.net, bar_end)
            if bar_end % 300:
                continue
            T = bar_end
            clock.now = float(T)
            res.equity.append((T, acc.balance))
            res.decisions += 1
            cands = []
            for s in symbols:
                st = data[s].stats_24h(T)
                if st:
                    chg, vol, qv = st
                    cands.append((min(98.0, abs(chg) * 4.5 + vol * 2.0 + min(20.0, qv / 100_000_000)), s, chg, vol))
            cands.sort(reverse=True)
            if not cands:
                continue
            regime = arb.classify_regime(cands[-1][2], cands[-1][3])   # controller behaviour: last coin's regime
            coin_regime = {s: arb.classify_regime(chg, vol) for _, s, chg, vol in cands}
            btc = data.get("BTCUSDT")
            trend = btc_trend([c.close for c in btc.closed(300, T, 15)], [c.close for c in btc.with_forming(3600, T, 20)]) if btc else "NEUTRAL"
            per_sym = []
            for _, s, chg, vol in cands:
                d = data[s]
                m5 = d.closed(300, T, 30)
                m15 = d.with_forming(900, T, 30)
                h1 = d.with_forming(3600, T, 50)
                if len(m5) < 30 or len(m15) < 20 or len(h1) < 30:
                    continue
                opps = []
                if "A" in p.engines:
                    opps.append(engines["A"].evaluate(s, m5, h1, m15))
                if "B" in p.engines:
                    opps.append(engines["B"].evaluate(s, m5, h1, m15))
                if "C" in p.engines:
                    opps.append(engines["C"].evaluate(s, m5, m15))
                opps = [o for o in opps if o]
                for o in opps:
                    res.signals[o.engine] = res.signals.get(o.engine, 0) + 1
                best = arb.arbitrate(opps, regime) if opps else None
                if best:
                    per_sym.append(best)
            per_sym.sort(key=lambda o: o.confidence_score, reverse=True)
            for opp in per_sym:
                if len(open_pos) >= r["max_positions"]:
                    if not (p.swap and opp.confidence_score >= OPPORTUNITY_SWAP_MIN_SCORE / 100.0):
                        break
                    victim = None
                    for pos in open_pos:
                        if pos.symbol == opp.symbol or pos.t1_hit or T - pos.entry_time < STAGNATION_TIMEOUT_SECONDS:
                            continue
                        px = float(data[pos.symbol].c[data[pos.symbol].idx(T - 60)])
                        cover = pos.entry * (1 + TRUE_FEE_BUFFER_PCT if pos.direction == "LONG" else 1 - TRUE_FEE_BUFFER_PCT)
                        if (px >= cover) if pos.direction == "LONG" else (px <= cover):
                            victim = (pos, px)
                            break
                    if not victim:
                        break
                    pos, px = victim
                    before = pos.net
                    sim.book(pos, pos.open_qty, sim.exit_fill(pos.direction, px))
                    pos.exit_price, pos.exit_time, pos.reason = sim.exit_fill(pos.direction, px), T, "STAGNANT_SWAP"
                    acc.add(pos.net - before)
                    open_pos.remove(pos)
                    res.trades.append(pos)
                    quar.record(pos.symbol, pos.net, T)
                account = acc.as_account()
                if account.is_locked:
                    res.locked_steps += 1
                last_ts = max([last_open] + [pos.entry_time for pos in open_pos])
                ok, qty, reason = risk.approve_trade(account, opp, [pos.as_position() for pos in open_pos],
                                                     sector=SECTOR.get(opp.symbol, "MAJOR"), btc_trend=trend,
                                                     last_trade_time=last_ts, is_quarantined=quar.active(opp.symbol, T),
                                                     quarantine_reason="")
                if not ok:
                    key = reason.split("(")[0].split(".")[0][:60].strip()
                    res.rejections[key] = res.rejections.get(key, 0) + 1
                    continue
                d = data[opp.symbol]
                i = d.idx(T)
                if i is None:
                    continue
                fill = sim.entry_fill(opp.direction, float(d.o[i]))
                if (opp.direction == "LONG" and fill <= opp.stop_loss) or (opp.direction == "SHORT" and fill >= opp.stop_loss):
                    res.rejections["fill through stop"] = res.rejections.get("fill through stop", 0) + 1
                    continue
                n_sig += 1
                pos = sim.open(f"{p.name}:{opp.symbol}:{T}:{n_sig}", opp.symbol, opp.engine, opp.direction, fill, opp.stop_loss,
                               qty, T, qty * abs(opp.current_price - opp.stop_loss), confidence=opp.confidence_score,
                               regime=regime, coin_regime=coin_regime.get(opp.symbol, "?"), session=session_of(T),
                               btc_trend=trend, signal_price=opp.current_price)
                acc.add(-pos.fees)
                open_pos.append(pos)
                last_open = float(T)
            if verbose and (T // 300) % 2016 == 0:
                print(f"  [{p.name}] {time.strftime('%Y-%m-%d', time.gmtime(T))}: balance {acc.balance:,.2f}, trades {len(res.trades)}, "
                      f"open {len(open_pos)} ({time.time() - t0_wall:.0f}s)", flush=True)
    finally:
        risk_mod.time = real_time
    for pos in open_pos:
        d = data[pos.symbol]
        i = d.idx(end_ts - 60) or (len(d.c) - 1)
        fill = sim.exit_fill(pos.direction, float(d.c[i]))
        sim.book(pos, pos.open_qty, fill)
        pos.exit_price, pos.exit_time, pos.reason = fill, end_ts, "END_OF_TEST"
        res.trades.append(pos)
    for pos in res.trades:
        excursion(data[pos.symbol], pos, p.horizon_min)
    if p.engine_a == "v2" and "A" in p.engines:
        res.stage_report = eng_a.stage_report()
    return res


def random_control(p: Params, trades: List[SimPosition], data: Dict[str, CoinData], end_ts: int, seed: int) -> float:
    """Same entries (time, coin, stop width, size), coin-flip direction, identical exit simulation."""
    sim = Sim(p)
    rng = random.Random(seed)
    total = 0.0
    for t in trades:
        d = data[t.symbol]
        i0 = d.idx(t.entry_time)
        if i0 is None:
            continue
        direction = rng.choice(("LONG", "SHORT"))
        fill = sim.entry_fill(direction, float(d.o[i0]))
        width = abs(t.entry - t.stop0)
        stop = fill - width if direction == "LONG" else fill + width
        pos = sim.open("ctrl", t.symbol, "RANDOM", direction, fill, stop, t.qty, t.entry_time, t.risk_dollars,
                       confidence=0, regime="", coin_regime="", session="", btc_trend="", signal_price=fill)
        closed = False
        for m in range(t.entry_time, end_ts, 60):
            i = d.idx(m)
            if i is None:
                continue
            _, closed = sim.process_bar(pos, float(d.o[i]), float(d.h[i]), float(d.l[i]), float(d.c[i]), m + 60)
            if closed:
                break
        if not closed:
            i = d.idx(end_ts - 60) or (len(d.c) - 1)
            sim.book(pos, pos.open_qty, sim.exit_fill(pos.direction, float(d.c[i])))
        total += pos.net
    return total


# ── reporting ────────────────────────────────────────────────────────────────

def _summ(trades: List[SimPosition]) -> Dict:
    class _T:  # adapter for research.crypto_backtest.summarize (reads .gross .fees .risk_dollars)
        __slots__ = ("gross", "fees", "risk_dollars")

        def __init__(self, t):
            self.gross, self.fees, self.risk_dollars = t.gross, t.fees, t.risk_dollars
    s = summarize([_T(t) for t in trades])
    if s["profit_factor"] == float("inf"):
        s["profit_factor"] = None
    return s


def _group(trades, key) -> Dict[str, Dict]:
    g: Dict[str, List[SimPosition]] = {}
    for t in trades:
        g.setdefault(key(t), []).append(t)
    return {k: _summ(v) for k, v in sorted(g.items())}


def excursion_table(trades: List[SimPosition]) -> Dict:
    n = len(trades)
    if not n:
        return {}
    out = {"n": n, "mfe_r_median": statistics.median(t.mfe_r for t in trades),
           "mae_r_median": statistics.median(t.mae_r for t in trades),
           "stop_hit_within_horizon": sum(1 for t in trades if t.time_to_stop_min is not None) / n,
           "median_minutes_to_stop": statistics.median([t.time_to_stop_min for t in trades if t.time_to_stop_min]) if any(t.time_to_stop_min for t in trades) else None}
    for thr in R_THRESHOLDS:
        key = f"{thr:g}R"
        hit = [t for t in trades if t.reached_r.get(key)]
        out[f"reach_{key}_before_stop"] = len(hit) / n
        out[f"median_minutes_to_{key}"] = statistics.median([t.time_to_r[key] for t in hit]) if hit else None
    return out


def split_halves(trades: List[SimPosition], start_ts: int, end_ts: int) -> Dict:
    mid = start_ts + (end_ts - start_ts) // 2
    first = [t for t in trades if t.entry_time < mid]
    second = [t for t in trades if t.entry_time >= mid]
    return {"split_at": time.strftime("%Y-%m-%d", time.gmtime(mid)), "first_half": _summ(first), "second_half": _summ(second)}


def dataset_hash(data: Dict[str, CoinData]) -> str:
    h = hashlib.sha1()
    for s in sorted(data):
        d = data[s]
        h.update(f"{s}:{len(d.t)}:{int(d.t[0])}:{int(d.t[-1])}:{np.nansum(d.c):.3f}".encode())
    return h.hexdigest()[:12]


def _fmt_row(name: str, s: Dict) -> str:
    pf = "inf" if s["profit_factor"] is None else f"{s['profit_factor']:.2f}"
    return (f"  {name:<22} {s['trades']:>5} trades  win {s['win_rate']*100:5.1f}%  gross {s['gross']:+9.2f}  fees {s['fees']:7.2f}  "
            f"net {s['net']:+9.2f}  PF {pf:>5}  avg R {s['avg_R']:+.3f}")


def format_report(p: Params, res: Result, controls: List[float], span: str, coins: List[str], start_ts: int, end_ts: int,
                  ds_hash: str, run_id: str) -> Tuple[str, Dict]:
    s = _summ(res.trades)
    r = p.resolved()
    L = [f"Crypto Sentinel V2 research run: {p.name}  (run {run_id}, config {p.config_hash()}, dataset {ds_hash})",
         "=" * 100, p.note,
         f"profile {p.profile} | engines {p.engines} (A {p.engine_a}) | exits {p.exit_mode} T1 {r['t1_r']}R x{r['t1_fraction']:.2f} "
         f"T2 {r['t2_r']}R | max positions {r['max_positions']} | daily lock {r['max_dd']}% | risk {r['risk_pct']}% cap {r['cap']} | "
         f"fee {p.fee_pct}%/side slip {p.slippage_pct}% | stagnation {p.stagnation} swap {p.swap}",
         f"coins {', '.join(c.replace('USDT', '') for c in coins)} | data window {span} | "
         f"EFFECTIVE trading window {time.strftime('%Y-%m-%d', time.gmtime(res.t_start))}..{span.split('..')[1]} "
         f"({(end_ts - res.t_start) // 86400} days; trading starts once the youngest coin has history) | decisions {res.decisions:,}", ""]
    pf = "inf" if s["profit_factor"] is None else f"{s['profit_factor']:.2f}"
    L.append(f"trades {s['trades']} | net {s['net']:+.2f} on $1,000 ({s['net']/10:+.2f}%) | gross {s['gross']:+.2f} | fees {s['fees']:.2f} | "
             f"win {s['win_rate']*100:.1f}% | PF {pf} | avg net R {s['avg_R']:+.3f} | max DD {max_drawdown(res.equity):.2f}%")
    L.append("signals: " + ", ".join(f"{k} {v:,}" for k, v in sorted(res.signals.items())) + f" | decisions while locked {res.locked_steps:,}")
    if res.stage_report:
        L += ["Engine A stage counts (every evaluation, both sides):"] + ["  " + x for x in res.stage_report.splitlines()]
    L.append("")
    groups = {"engine": _group(res.trades, lambda t: t.engine), "coin": _group(res.trades, lambda t: t.symbol),
              "month": _group(res.trades, lambda t: time.strftime("%Y-%m", time.gmtime(t.entry_time))),
              "coin_regime": _group(res.trades, lambda t: t.coin_regime), "session": _group(res.trades, lambda t: t.session),
              "direction": _group(res.trades, lambda t: t.direction), "exit": _group(res.trades, lambda t: t.reason),
              "btc_trend": _group(res.trades, lambda t: t.btc_trend)}
    for title, g in groups.items():
        L.append(f"by {title}")
        L += [_fmt_row(k, v) for k, v in g.items()]
    L.append("")
    halves = split_halves(res.trades, res.t_start, end_ts)
    L.append(f"chronological split at {halves['split_at']}:")
    L.append(_fmt_row("first half", halves["first_half"]))
    L.append(_fmt_row("second half", halves["second_half"]))
    ex = excursion_table(res.trades)
    if ex:
        L.append("")
        L.append(f"excursion within {p.horizon_min} min of entry (initial stop only, pessimistic): median MFE {ex['mfe_r_median']:.2f}R, "
                 f"median MAE {ex['mae_r_median']:.2f}R, stop hit {ex['stop_hit_within_horizon']*100:.1f}%"
                 + (f" (median {ex['median_minutes_to_stop']:.0f} min)" if ex['median_minutes_to_stop'] else ""))
        L.append("  reached before the stop: " + ", ".join(
            f"{thr:g}R {ex[f'reach_{thr:g}R_before_stop']*100:.1f}%" + (f" (med {ex[f'median_minutes_to_{thr:g}R']:.0f}m)" if ex[f'median_minutes_to_{thr:g}R'] else "")
            for thr in R_THRESHOLDS))
    L.append("")
    L.append("risk-gate rejections: " + ", ".join(f"{k}: {v:,}" for k, v in sorted(res.rejections.items(), key=lambda kv: -kv[1])[:12]))
    p95 = float(np.percentile(controls, 95)) if controls else None
    if controls:
        L.append(f"random-direction controls ({len(controls)}): median {statistics.median(controls):+.2f}, 95th pct {p95:+.2f}, "
                 f"min {min(controls):+.2f}, max {max(controls):+.2f} | strategy beats 95th pct: {s['net'] > p95}")
    months_pos = sum(1 for v in groups["month"].values() if v["net"] > 0)
    gate = {"net_pf_ge_1_30": (s["profit_factor"] or 0) >= 1.30, "net_positive": s["net"] > 0,
            "max_dd_below_10pct": max_drawdown(res.equity) < 10.0, "beats_random_p95": bool(controls) and s["net"] > p95,
            "second_half_pf_ge_1_20": (halves["second_half"]["profit_factor"] or 0) >= 1.20 and halves["second_half"]["trades"] >= 100}
    L.append("spec gates: " + ", ".join(f"{k} {v}" for k, v in gate.items()) + f" | positive months {months_pos}/{len(groups['month'])}")
    L.append("==> " + ("ALL GATES PASS (development validation only; locked out-of-sample still required)" if all(gate.values()) else "FAIL"))
    summary = {"experiment": p.name, "note": p.note, "run_id": run_id, "config_hash": p.config_hash(), "dataset_hash": ds_hash,
               "params": asdict(p), "resolved": r, "span": span, "coins": coins, "decisions": res.decisions,
               "effective_start": time.strftime("%Y-%m-%d", time.gmtime(res.t_start)), "effective_days": (end_ts - res.t_start) // 86400,
               "summary": s, "max_drawdown_pct": max_drawdown(res.equity), "signals": res.signals, "locked_steps": res.locked_steps,
               "stage_report": res.stage_report, "groups": groups, "halves": halves, "excursion": ex,
               "rejections": res.rejections, "controls": controls, "controls_p95": p95, "gates": gate, "positive_months": months_pos}
    return "\n".join(L), summary


def write_trades_csv(path: str, trades: List[SimPosition]):
    cols = ["signal_id", "symbol", "engine", "direction", "confidence", "regime_used", "coin_regime", "session", "btc_trend",
            "entry_time_utc", "signal_price", "entry_fill", "initial_stop", "t1", "t2", "t1_fraction", "qty", "risk_dollars",
            "exit_time_utc", "exit_fill", "exit_reason", "gross", "fees", "slippage_cost", "net", "net_r", "t1_hit",
            "mfe_r", "mae_r", "minutes_to_stop"] + [f"reached_{t:g}R" for t in R_THRESHOLDS] + [f"minutes_to_{t:g}R" for t in R_THRESHOLDS]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for t in trades:
            w.writerow([t.signal_id, t.symbol, t.engine, t.direction, t.confidence, t.regime, t.coin_regime, t.session, t.btc_trend,
                        time.strftime("%Y-%m-%d %H:%M", time.gmtime(t.entry_time)), t.signal_price, round(t.entry, 6), t.stop0, t.t1, t.t2,
                        t.t1_fraction, t.qty, round(t.risk_dollars, 4),
                        time.strftime("%Y-%m-%d %H:%M", time.gmtime(t.exit_time)) if t.exit_time else "", round(t.exit_price or 0, 6),
                        t.reason, round(t.gross, 4), round(t.fees, 4), round(t.slippage_cost, 4), round(t.net, 4), round(t.net_r, 4),
                        int(t.t1_hit), t.mfe_r, t.mae_r, t.time_to_stop_min if t.time_to_stop_min is not None else ""]
                       + [int(bool(t.reached_r.get(f"{x:g}R"))) for x in R_THRESHOLDS]
                       + [t.time_to_r.get(f"{x:g}R") or "" for x in R_THRESHOLDS])


def summary_table(out_dir: str) -> str:
    rows = []
    for fn in sorted(os.listdir(out_dir)):
        if fn.endswith(".json"):
            with open(os.path.join(out_dir, fn)) as f:
                j = json.load(f)
            s, ex, h = j["summary"], j.get("excursion", {}), j["halves"]
            pf = "inf" if s["profit_factor"] is None else f"{s['profit_factor']:.2f}"
            pf2 = h["second_half"]["profit_factor"]
            pf2 = "inf" if pf2 is None else f"{pf2:.2f}"
            rows.append(f"| {j['experiment']} | {j.get('effective_days', '?')}d | {s['trades']} | {s['win_rate']*100:.1f}% | {s['gross']:+.0f} | {s['fees']:.0f} | {s['net']:+.0f} | {pf} | "
                        f"{s['avg_R']:+.3f} | {j['max_drawdown_pct']:.1f}% | {pf2} | "
                        f"{(j['controls_p95'] if j['controls_p95'] is not None else float('nan')):+.0f} | "
                        f"{ex.get('reach_1R_before_stop', 0)*100:.0f}% / {ex.get('reach_2R_before_stop', 0)*100:.0f}% | {'PASS' if all(j['gates'].values()) else 'fail'} |")
    head = ("| experiment | window | trades | win | gross $ | fees $ | net $ | PF | avg R | max DD | 2nd-half PF | random p95 $ | reach 1R / 2R | gates |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    return head + "\n" + "\n".join(rows)


# ── main ─────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(description="Crypto Sentinel V2 research backtest")
    ap.add_argument("--experiment", help="name from --list")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--summary", action="store_true", help="markdown table over the JSON results in the output dir")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--coins", default=",".join(s.replace("USDT", "") for s in REAL_PRIME_SYMBOLS))
    ap.add_argument("--days", type=int, default=183)
    ap.add_argument("--end", default="2026-11-23T00:00", help="UTC end of the test window (fixed so runs are comparable)")
    ap.add_argument("--controls", type=int, default=20)
    ap.add_argument("--out-dir", default=OUT_DIR)
    args = ap.parse_args(argv)
    if args.list:
        for p in EXPERIMENTS.values():
            print(f"{p.name:<28} {p.note}")
        return
    if args.summary:
        print(summary_table(args.out_dir))
        return
    if not args.experiment or args.experiment not in EXPERIMENTS:
        ap.error("--experiment is required; see --list")
    p = EXPERIMENTS[args.experiment]
    os.makedirs(args.out_dir, exist_ok=True)
    coins = [f"{c.strip().upper()}USDT" for c in args.coins.split(",") if c.strip()]
    end_ts = int(time.mktime(time.strptime(args.end, "%Y-%m-%dT%H:%M")) - time.timezone)
    end_ts -= end_ts % 3600
    start_ts = end_ts - args.days * 86400
    data = {}
    for s in coins:
        d = load_coin(args.db, s, start_ts - 3 * 86400, end_ts)
        if d is None or len(d.t) < 10000:
            print(f"  {s}: not enough 1m data; skipped", flush=True)
            continue
        data[s] = d
    if "BTCUSDT" not in data:
        print("BTCUSDT data is required (trend shield).")
        return
    print(f"loaded {len(data)} coins; running {p.name} ...", flush=True)
    span = f"{time.strftime('%Y-%m-%d', time.gmtime(start_ts))}..{time.strftime('%Y-%m-%d', time.gmtime(end_ts))}"
    run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    t0 = time.time()
    res = run(p, data, start_ts, end_ts)
    print(f"  {len(res.trades)} trades in {time.time() - t0:.0f}s; running {args.controls} random-direction controls ...", flush=True)
    controls = [random_control(p, res.trades, data, end_ts, seed) for seed in range(args.controls)]
    text, summary = format_report(p, res, controls, span, list(data), start_ts, end_ts, dataset_hash(data), run_id)
    print("\n" + text)
    base = os.path.join(args.out_dir, p.name)
    with open(base + ".txt", "w") as f:
        f.write(text + "\n")
    with open(base + ".json", "w") as f:
        json.dump(summary, f, indent=1, default=str)
    write_trades_csv(base + "_trades.csv", res.trades)
    print(f"\nwritten: {base}.txt / .json / _trades.csv")


if __name__ == "__main__":
    main()
