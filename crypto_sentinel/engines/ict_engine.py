"""
Engine A: ICT Liquidity Reversal
Detects price reversal following a sweep of reference highs/lows + MSS + FVG + 50% CE pullback.
Codifies the 6-step sequence from Page 3 of the Crypto Sentinel Strategy Specification.

V2 (research spec, section 03 "Engine A: debug before redesign")
----------------------------------------------------------------
The V1 rule (kept below as ICTLiquidityEngineV1, unchanged) produced zero trades in both
pre-registered backtests. The reason is structural, not a data problem:

  * Its reference range was the last 15 M15 bars, which COVER the same minutes as the 10 M5 bars
    it searched for the sweep. A low inside that overlap can never be "below" a range that
    contains it, so the sweep could only sit in the 1-3 most recent M5 bars.
  * The structure shift, the fair value gap and the retracement were all required inside the
    last 3-4 bars as well. A sweep in the last 2 bars followed by a 3-bar displacement and a
    pullback bar needs 5+ bars: the conditions could not all be true at once.

ICTLiquidityEngine (V2) keeps the same six ideas and lets them happen in order across the last
SEQUENCE_BARS closed M5 bars, with a reference range taken from M15 bars that closed BEFORE that
window. Every evaluation increments stage counters (self.stages) and records the first failing
stage (self.last_reject) so a backtest can show where candidate setups die. No new filters were
added: that would be redesign, which the spec defers until the debugged engine is measured.
"""

from typing import Dict, List, Optional, Tuple
from crypto_sentinel.models import CryptoCandle, AnalysisOpportunity
from crypto_sentinel.config import TARGET_1_R, TARGET_2_R


def _px(x: float, ref: float) -> float:
    return round(x, 4 if ref < 1 else 2)


class ICTLiquidityEngine:
    """V2: causal, multi-bar sweep -> MSS -> FVG -> 50% CE retracement, with stage instrumentation."""

    name = "A_ICT_LIQUIDITY"
    SEQUENCE_BARS = 12       # the whole sequence must complete inside the last 12 closed M5 bars (60 min)
    REF_BARS_M15 = 16        # reference range: 16 M15 bars (4h) that closed before the sequence window
    SWING_BARS = 4           # bars before the sweep that define the minor swing broken by the MSS
    STAGES = ("evaluated", "sweep", "mss", "fvg", "retrace", "invalidated", "stale_touch", "confirmed")

    def __init__(self):
        self.name = ICTLiquidityEngine.name
        self.stages: Dict[str, int] = {f"{side}_{st}": 0 for side in ("long", "short") for st in self.STAGES}
        self.last_reject: str = ""

    # ── instrumentation ─────────────────────────────────────────────────────
    def _count(self, side: str, stage: str):
        self.stages[f"{side}_{stage}"] += 1

    def stage_report(self) -> str:
        rows = []
        for side in ("long", "short"):
            rows.append(side + ": " + ", ".join(f"{st} {self.stages[f'{side}_{st}']:,}" for st in self.STAGES))
        return "\n".join(rows)

    # ── reference range ─────────────────────────────────────────────────────
    def _reference(self, m5: List[CryptoCandle], h1: List[CryptoCandle],
                   m15: Optional[List[CryptoCandle]]) -> Optional[Tuple[float, float]]:
        """High/low of the M15 bars that closed before the sequence window (fallback: closed H1 bars)."""
        # The window is SEQUENCE_BARS M5 bars = SEQUENCE_BARS/3 M15 bars; the last M15 bar handed in
        # may still be forming, so one more is dropped to stay causal.
        skip = self.SEQUENCE_BARS // 3 + 1
        if m15 and len(m15) >= self.REF_BARS_M15 + skip:
            src = m15[-(self.REF_BARS_M15 + skip):-skip]
        elif len(h1) >= 8:
            src = h1[-8:-2]   # 6 closed H1 bars, dropping the forming one and the one the window overlaps
        else:
            return None
        return max(c.high for c in src), min(c.low for c in src)

    # ── the sequence, one side at a time ────────────────────────────────────
    def _long_setup(self, m5: List[CryptoCandle], ref_low: float) -> Optional[dict]:
        side = "long"
        n = len(m5)
        w0 = n - self.SEQUENCE_BARS                  # first index of the sequence window
        # 1. sweep of sell-side liquidity: the lowest low in the window, below the reference low
        s = min(range(w0, n), key=lambda i: m5[i].low)
        sweep_low = m5[s].low
        if sweep_low >= ref_low:
            self.last_reject = "no_sweep"
            return None
        self._count(side, "sweep")
        if s >= n - 2:                                # needs room for displacement + retracement
            self.last_reject = "sweep_too_recent"
            return None
        # 2. market structure shift: first CLOSE above the minor swing high formed before/at the sweep
        swing_high = max(c.high for c in m5[max(0, s - self.SWING_BARS):s + 1])
        j = next((i for i in range(s + 1, n) if m5[i].close > swing_high), None)
        if j is None:
            self.last_reject = "no_mss"
            return None
        self._count(side, "mss")
        # 3. bullish fair value gap in the displacement leg after the sweep: bar[i-1].high < bar[i+1].low.
        #    The LATEST gap of the leg is used: it is the one price retraces into first.
        fvg = None
        for i in range(n - 3, s, -1):                 # the gap must be complete before the retracement bar
            prev_c, disp, nxt = m5[i - 1], m5[i], m5[i + 1]
            if i - 1 >= s and nxt.low > prev_c.high and disp.is_bullish:
                fvg = (i + 1, prev_c.high, nxt.low)   # (index of the bar that completed it, bottom, top)
                break
        if fvg is None:
            self.last_reject = "no_fvg"
            return None
        self._count(side, "fvg")
        k, fvg_bottom, fvg_top = fvg
        ce = (fvg_top + fvg_bottom) / 2.0
        # 4. retracement: the LAST closed bar is the first to trade back into the gap
        cur = m5[-1]
        if cur.low > fvg_top:
            self.last_reject = "no_retrace"
            return None
        self._count(side, "retrace")
        # 5. invalidation: a body close below the 50% level (this bar or an earlier touch) voids the setup
        if cur.close < ce or any(m5[i].close < ce for i in range(k + 1, n - 1)):
            self._count(side, "invalidated")
            self.last_reject = "invalidated_below_ce"
            return None
        # 6. first touch only: an earlier bar already inside the gap means the entry bar has passed
        if any(m5[i].low <= fvg_top for i in range(k + 1, n - 1)):
            self._count(side, "stale_touch")
            self.last_reject = "stale_touch"
            return None
        return {"sweep_idx": s, "mss_idx": j, "fvg_idx": k, "sweep_level": sweep_low,
                "fvg_bottom": fvg_bottom, "fvg_top": fvg_top, "ce": ce}

    def _short_setup(self, m5: List[CryptoCandle], ref_high: float) -> Optional[dict]:
        side = "short"
        n = len(m5)
        w0 = n - self.SEQUENCE_BARS
        s = max(range(w0, n), key=lambda i: m5[i].high)
        sweep_high = m5[s].high
        if sweep_high <= ref_high:
            self.last_reject = "no_sweep"
            return None
        self._count(side, "sweep")
        if s >= n - 2:
            self.last_reject = "sweep_too_recent"
            return None
        swing_low = min(c.low for c in m5[max(0, s - self.SWING_BARS):s + 1])
        j = next((i for i in range(s + 1, n) if m5[i].close < swing_low), None)
        if j is None:
            self.last_reject = "no_mss"
            return None
        self._count(side, "mss")
        fvg = None
        for i in range(n - 3, s, -1):                 # latest complete gap of the leg, as on the long side
            prev_c, disp, nxt = m5[i - 1], m5[i], m5[i + 1]
            if i - 1 >= s and nxt.high < prev_c.low and not disp.is_bullish:
                fvg = (i + 1, nxt.high, prev_c.low)   # (index, bottom, top)
                break
        if fvg is None:
            self.last_reject = "no_fvg"
            return None
        self._count(side, "fvg")
        k, fvg_bottom, fvg_top = fvg
        ce = (fvg_top + fvg_bottom) / 2.0
        cur = m5[-1]
        if cur.high < fvg_bottom:
            self.last_reject = "no_retrace"
            return None
        self._count(side, "retrace")
        if cur.close > ce or any(m5[i].close > ce for i in range(k + 1, n - 1)):
            self._count(side, "invalidated")
            self.last_reject = "invalidated_above_ce"
            return None
        if any(m5[i].high >= fvg_bottom for i in range(k + 1, n - 1)):
            self._count(side, "stale_touch")
            self.last_reject = "stale_touch"
            return None
        return {"sweep_idx": s, "mss_idx": j, "fvg_idx": k, "sweep_level": sweep_high,
                "fvg_bottom": fvg_bottom, "fvg_top": fvg_top, "ce": ce}

    # ── public API (same signature as V1) ───────────────────────────────────
    def evaluate(self, symbol: str, m5_candles: List[CryptoCandle], h1_candles: List[CryptoCandle],
                 m15_candles: Optional[List[CryptoCandle]] = None) -> Optional[AnalysisOpportunity]:
        self.last_reject = ""
        if len(m5_candles) < self.SEQUENCE_BARS + self.SWING_BARS + 1 or len(h1_candles) < 8:
            self.last_reject = "not_enough_bars"
            return None
        ref = self._reference(m5_candles, h1_candles, m15_candles)
        if ref is None:
            self.last_reject = "no_reference"
            return None
        ref_high, ref_low = ref
        self._count("long", "evaluated")
        self._count("short", "evaluated")
        current_price = m5_candles[-1].close

        setup = self._long_setup(m5_candles, ref_low)
        if setup:
            stop_loss = _px(setup["sweep_level"] * 0.998, setup["sweep_level"])
            risk_pts = current_price - stop_loss
            if risk_pts > 0:
                self._count("long", "confirmed")
                return AnalysisOpportunity(
                    symbol=symbol, engine=self.name, direction="LONG", status="OPPORTUNITY_CONFIRMED",
                    confidence_score=0.88,
                    reason=(f"Swept Sell-Side Liquidity at {ref_low:.2f} ({setup['sweep_idx'] - len(m5_candles)} bars), "
                            f"M5 close broke structure, bullish FVG formed; first retest of the gap, holding its 50% CE."),
                    current_price=current_price, stop_loss=stop_loss,
                    target_1=_px(current_price + risk_pts * TARGET_1_R, current_price),
                    target_2=_px(current_price + risk_pts * TARGET_2_R, current_price),
                    risk_r=1.0, sweep_level=ref_low,
                    fvg_bounds=f"[{setup['fvg_bottom']:.2f} - {setup['fvg_top']:.2f}] (CE: {setup['ce']:.2f})")
            self.last_reject = "non_positive_risk"
        long_reject = self.last_reject

        setup = self._short_setup(m5_candles, ref_high)
        if setup:
            stop_loss = _px(setup["sweep_level"] * 1.002, setup["sweep_level"])
            risk_pts = stop_loss - current_price
            if risk_pts > 0:
                self._count("short", "confirmed")
                return AnalysisOpportunity(
                    symbol=symbol, engine=self.name, direction="SHORT", status="OPPORTUNITY_CONFIRMED",
                    confidence_score=0.86,
                    reason=(f"Swept Buy-Side Liquidity at {ref_high:.2f} ({setup['sweep_idx'] - len(m5_candles)} bars), "
                            f"M5 close broke structure, bearish FVG formed; first retest of the gap, holding its 50% CE."),
                    current_price=current_price, stop_loss=stop_loss,
                    target_1=_px(current_price - risk_pts * TARGET_1_R, current_price),
                    target_2=_px(current_price - risk_pts * TARGET_2_R, current_price),
                    risk_r=1.0, sweep_level=ref_high,
                    fvg_bounds=f"[{setup['fvg_bottom']:.2f} - {setup['fvg_top']:.2f}] (CE: {setup['ce']:.2f})")
            self.last_reject = "non_positive_risk"
        self.last_reject = f"long:{long_reject} short:{self.last_reject}"
        return None


class ICTLiquidityEngineV1:
    """The original Engine A, byte-for-byte in behaviour. Kept for baseline reproduction only."""

    def __init__(self):
        self.name = "A_ICT_LIQUIDITY"

    def evaluate(self, symbol: str, m5_candles: List[CryptoCandle], h1_candles: List[CryptoCandle], m15_candles: Optional[List[CryptoCandle]] = None) -> Optional[AnalysisOpportunity]:
        if len(m5_candles) < 20 or len(h1_candles) < 10:
            return None

        current_candle = m5_candles[-1]
        current_price = current_candle.close

        # 1. Establish institutional reference range using M15 and H1 prior highs and lows
        ref_source = m15_candles[-16:-1] if (m15_candles and len(m15_candles) >= 16) else h1_candles[-10:-1]
        ref_high = max(c.high for c in ref_source)
        ref_low = min(c.low for c in ref_source)

        # Macro H1 trend filter
        h1_trend_bullish = h1_candles[-1].close >= h1_candles[-6].close

        # 2. Check for Bullish Setup: Sweep of Sell-Side Liquidity (SSL) below ref_low
        recent_lows = [c.low for c in m5_candles[-10:]]
        lowest_recent = min(recent_lows)

        # Did a wick pierce below reference low?
        if lowest_recent < ref_low:
            # 3. Market Structure Shift (MSS): Has a recent candle closed above the previous minor swing high?
            swing_high = max(c.high for c in m5_candles[-6:-2])
            last_three_bodies = [c.body_high for c in m5_candles[-3:]]
            has_mss = any(bh > swing_high for bh in last_three_bodies)

            # 4. Fair Value Gap (FVG) Detection: Candle[i-2].high < Candle[i].low (bullish gap)
            fvg_found = False
            fvg_top = 0.0
            fvg_bottom = 0.0
            fvg_ce = 0.0

            for i in range(len(m5_candles) - 4, len(m5_candles) - 1):
                c_prev = m5_candles[i - 1]
                c_disp = m5_candles[i]
                c_next = m5_candles[i + 1]

                if c_next.low > c_prev.high and c_disp.is_bullish:
                    fvg_found = True
                    fvg_top = c_next.low
                    fvg_bottom = c_prev.high
                    fvg_ce = (fvg_top + fvg_bottom) / 2.0  # 50% Consequent Encroachment
                    break

            # 5 & 6. Pullback into Discount / 50% CE
            if has_mss and fvg_found and current_price <= fvg_top:
                # Invalidation check: did a candle body close below CE in wrong direction?
                if current_candle.body_low < fvg_ce:
                    return None # Invalidated

                stop_loss = round(lowest_recent * 0.998, 4 if lowest_recent < 1 else 2)
                risk_pts = current_price - stop_loss
                if risk_pts <= 0:
                    return None

                target_1 = round(current_price + (risk_pts * TARGET_1_R), 4 if current_price < 1 else 2)
                target_2 = round(current_price + (risk_pts * TARGET_2_R), 4 if current_price < 1 else 2)

                return AnalysisOpportunity(
                    symbol=symbol,
                    engine=self.name,
                    direction="LONG",
                    status="OPPORTUNITY_CONFIRMED",
                    confidence_score=0.88,
                    reason=f"Swept Sell-Side Liquidity at {ref_low:.2f}, confirmed M5 MSS break with 3-bar FVG. Price retesting 50% CE discount.",
                    current_price=current_price,
                    stop_loss=stop_loss,
                    target_1=target_1,
                    target_2=target_2,
                    risk_r=1.0,
                    sweep_level=ref_low,
                    fvg_bounds=f"[{fvg_bottom:.2f} - {fvg_top:.2f}] (CE: {fvg_ce:.2f})"
                )

        # 2b. Check for Bearish Setup: Sweep of Buy-Side Liquidity (BSL) above ref_high
        recent_highs = [c.high for c in m5_candles[-10:]]
        highest_recent = max(recent_highs)

        if highest_recent > ref_high:
            swing_low = min(c.low for c in m5_candles[-6:-2])
            last_three_bodies = [c.body_low for c in m5_candles[-3:]]
            has_mss = any(bl < swing_low for bl in last_three_bodies)

            fvg_found = False
            fvg_top = 0.0
            fvg_bottom = 0.0
            fvg_ce = 0.0

            for i in range(len(m5_candles) - 4, len(m5_candles) - 1):
                c_prev = m5_candles[i - 1]
                c_disp = m5_candles[i]
                c_next = m5_candles[i + 1]

                if c_next.high < c_prev.low and not c_disp.is_bullish:
                    fvg_found = True
                    fvg_top = c_prev.low
                    fvg_bottom = c_next.high
                    fvg_ce = (fvg_top + fvg_bottom) / 2.0
                    break

            if has_mss and fvg_found and current_price >= fvg_bottom:
                if current_candle.body_high > fvg_ce:
                    return None

                stop_loss = round(highest_recent * 1.002, 4 if highest_recent < 1 else 2)
                risk_pts = stop_loss - current_price
                if risk_pts <= 0:
                    return None

                target_1 = round(current_price - (risk_pts * TARGET_1_R), 4 if current_price < 1 else 2)
                target_2 = round(current_price - (risk_pts * TARGET_2_R), 4 if current_price < 1 else 2)

                return AnalysisOpportunity(
                    symbol=symbol,
                    engine=self.name,
                    direction="SHORT",
                    status="OPPORTUNITY_CONFIRMED",
                    confidence_score=0.86,
                    reason=f"Swept Buy-Side Liquidity at {ref_high:.2f}, confirmed M5 MSS break with 3-bar FVG. Price retesting 50% CE premium.",
                    current_price=current_price,
                    stop_loss=stop_loss,
                    target_1=target_1,
                    target_2=target_2,
                    risk_r=1.0,
                    sweep_level=ref_high,
                    fvg_bounds=f"[{fvg_bottom:.2f} - {fvg_top:.2f}] (CE: {fvg_ce:.2f})"
                )

        return None
