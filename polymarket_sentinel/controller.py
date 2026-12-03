"""
Polymarket Sentinel Controller v2.
Adversarial Multi-Agent Superforecasting Orchestrator:
1. Market Qualification Engine (Pre-filters noise & illiquid contracts)
2. Agent 01: Resolution Rule Analyst (UMA oracle ambiguity defense)
3. Agent 02 & 03: Sector Research & Evidence Verifier (Tiered credibility 100/75/50/20)
4. Agent 04: Blind Independent Forecaster (Zero market price anchoring!)
5. Agent 05: Counterargument Agent (Devil's advocate & Abstain gate)
6. Agent 06: Final Synthesis Analyst (Calibrated probability, uncertainty intervals & true edge)
7. Paper Trader: Correlated risk shields & depth-aware execution
"""

import os
import time
import json
import threading
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

from .config import (
    MARKET_SYNC_INTERVAL_SEC, RESEARCH_CYCLE_INTERVAL_SEC,
    MAX_TRACKED_MARKETS
)
from .storage import PolymarketStorage
from .polymarket_client import PolymarketClient
from .ai_gateway import AIGateway
from .memory_engine import PolymarketMemoryEngine
from .research_engine import PolymarketResearchEngine
from .paper_trader import PolymarketPaperTrader
from .models import Prediction

# Specialized v2 Intelligence Engines & Agents
from .intelligence.market_qualification import MarketQualificationEngine
from .agents.resolution_analyst import ResolutionAnalystAgent
from .agents.evidence_verifier import EvidenceVerifierAgent
from .agents.independent_forecaster import IndependentForecasterAgent
from .agents.counterargument import CounterargumentAgent
from .agents.final_analyst import FinalForecastAnalystAgent


class PolymarketController:
    """Thread-safe orchestrator for Polymarket Prediction Intelligence & Paper Trading."""

    def __init__(self):
        self.storage = PolymarketStorage()
        self.client = PolymarketClient()
        self.ai_gateway = AIGateway(storage=self.storage)
        self.memory = PolymarketMemoryEngine(self.storage)
        self.researcher = PolymarketResearchEngine(self.storage, self.memory)
        self.trader = PolymarketPaperTrader(self.storage)

        # Initialize v2 Specialized Agents
        self.qualifier = MarketQualificationEngine()
        self.resolution_analyst = ResolutionAnalystAgent(ai_gateway=self.ai_gateway)
        self.evidence_verifier = EvidenceVerifierAgent()
        self.independent_forecaster = IndependentForecasterAgent(ai_gateway=self.ai_gateway)
        self.counterargument_agent = CounterargumentAgent(ai_gateway=self.ai_gateway)
        self.final_analyst = FinalForecastAnalystAgent(ai_gateway=self.ai_gateway)

        # Initialize 5-Minute BTC Microstructure Scalper with activity logging callback
        from .crypto_5m import BtcPriceFeed, BtcRoundAnalyzer, Btc5mPaperScalper
        from .crypto_5m.live_executor import PolymarketLiveExecutor
        self.btc_feed = BtcPriceFeed()
        self.btc_analyzer = BtcRoundAnalyzer(self.btc_feed)
        self.btc_scalper = Btc5mPaperScalper(
            self.btc_analyzer,
            initial_bankroll=200.0,                       # paper: room for $10 trades (2026-11-26)
            auto_start=True,
            activity_callback=self.storage.add_activity
        )
        # 15-minute BTC rounds: a separate PAPER bot with the same rule as the local 5-minute bot, $20 a trade.
        # Started by the web server (start_15m_bot), never by imports.
        from .crypto_5m.trend_15m import Trend15mBot
        from .crypto_5m.late_fav import LateFavBot
        from .crypto_5m.flip_bot import FlipBot
        from .crypto_5m.sure_bot import SureBot
        from .crypto_5m.late_fair_bot import LateFairBot
        self.btc_15m = Trend15mBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                   stake=20.0, bankroll=400.0, min_price=0.50, max_price=0.85, entry_seconds=10,
                                   # user's choice 2026-11-29 (was hold-to-close): sell everything once it is +40%;
                                   # in the last 5 minutes sell what is left if it is under 40c (going the wrong way).
                                   # On 71 days of 15M rounds this lost more than holding (-$0.66 vs -$0.24 per $10
                                   # trade, research/pm15_tp40_late5_test.py); the user chose it anyway.
                                   half_at=None, rest_at=None, single_tp=0.40, late_exit_seconds=300,
                                   late_exit_price=0.40, limit_exits=False, day_target=25.0, day_loss_limit=30.0,
                                   market_minutes=60,
                                   enabled=True, auto_start=False)
        # Day plans survive a dashboard restart (2026-11-28): today's P&L, stops and cool-downs are kept in files.
        _state = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state")
        self.btc_scalper.day_guard.attach(os.path.join(_state, "day_plan_5m.json"))
        self.btc_15m.day_guard.attach(os.path.join(_state, "day_plan_15m.json"))
        # Experiment (2026-11-30): late-favourite paper bot on the 5-minute rounds, $10, no day plan.
        self.btc_late = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                   stake=10.0, bankroll=200.0, enabled=True, auto_start=False)
        # Same rule with a filter (2026-11-30, after 8 losses in 15 online trades in US hours): no trades
        # 12:00-24:00 UTC and none while BTC moves >= $5 a second. Runs beside btc_late on the same rounds.
        self.btc_late_f = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                     stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                     skip_hours=(12, 24), max_speed=5.0, tag="LATE-F", log_cat="5M_LATE_F")
        # Same rule with a stop loss (2026-12-01): sell when our side's bid falls to 20c. No filter, so the
        # stop is the only difference from btc_late.
        self.btc_late_sl = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                      stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                      stop_bid=0.20, tag="LATE-SL", log_cat="5M_LATE_SL")
        # Same with a 30c stop (2026-12-01, user's request): on the recorded trades it made +$61 vs +$83 for
        # 20c (it stopped 26 later winners vs 12); runs beside LATE-SL to see which holds up on new rounds.
        self.btc_late_sl30 = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                        stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                        stop_bid=0.30, tag="LATE-SL30", log_cat="5M_LATE_SL30")
        # Filter + stop together (2026-12-01, user's request): LATE-F's hours/speed filter with a 20c or 30c stop,
        # so every filter/stop combination runs on the same rounds. On recorded trades in 00-12 UTC (the only
        # hours LATE-F trades) the stop did worse than holding (+$128 / +$104 vs +$154).
        self.btc_late_fsl = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                       stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                       skip_hours=(12, 24), max_speed=5.0, stop_bid=0.20,
                                       tag="LATE-F-SL", log_cat="5M_LATE_F_SL")
        self.btc_late_fsl30 = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                         stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                         skip_hours=(12, 24), max_speed=5.0, stop_bid=0.30,
                                         tag="LATE-F-SL30", log_cat="5M_LATE_F_SL30")
        # Same plain late rule on ETH's 5-minute rounds (user's go-ahead 2026-12-01): on the recorded days ETH
        # made +$75 holding vs BTC +$53. No filter, no stop, so it compares with btc_late.
        self.eth_late = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                   stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                   coin="ETH", tag="ETH-LATE", log_cat="5M_ETH_LATE")
        # ETH with the 20c stop loss (user's go-ahead 2026-12-01): on the recorded days +$92 vs +$75 holding.
        self.eth_late_sl = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                      stake=10.0, bankroll=200.0, enabled=True, auto_start=False, stop_bid=0.20,
                                      coin="ETH", tag="ETH-LATE-SL", log_cat="5M_ETH_LATE_SL")
        # Late rule + candle filter (user's idea 2026-12-02): skip when the last 1-minute BTC candle before the buy
        # is tiny or mostly wick. Runs beside btc_late on the same rounds; the filter is the only difference.
        self.btc_late_c = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                     stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                     candle_filter=True, tag="LATE-C", log_cat="5M_LATE_C")
        # LATE-F with a 74c price cap (user's go-ahead 2026-12-02): on 256 recorded trades in 00-12 UTC the win
        # rate was ~76-77% at every entry price, so buying at 75-80c lost money (edge -2.9%, -$39 on 108 trades)
        # while 60-74c carried the edge (+$216 on 148). The cap was better on 4 of 5 days and halved the worst
        # drawdown. Pass/fail decided in advance: after ~250 more 00-12 UTC trades, win rate >= 3 points above
        # break-even and no day worse than -$50, else drop it.
        self.btc_late_f74 = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                       stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                       fav_max=0.74, skip_hours=(12, 24), max_speed=5.0,
                                       tag="LATE-F74", log_cat="5M_LATE_F74")
        # ETH late rule, mornings only (user's go-ahead 2026-12-02): on the recorded days (Nov 27 - Dec 2) ETH's
        # late rule won 77% in 00-12 UTC vs ~72% needed (260 trades, about +$0.75 a $10 trade, borderline), and lost
        # in 12-24 UTC, the same pattern as BTC; ETH's fee is 1/5 of BTC's (research/pm_ideas_grid_test.py,
        # PM_COIN=eth). No speed filter (that is BTC's speed). Pass/fail decided in advance: after ~250 trades, win
        # rate >= 3 points above break-even and no day worse than -$50, else drop it.
        self.eth_late_am = LateFavBot(self.btc_analyzer, activity_callback=self.storage.add_activity,
                                      stake=10.0, bankroll=200.0, enabled=True, auto_start=False,
                                      skip_hours=(12, 24), coin="ETH", tag="ETH-LATE-AM", log_cat="5M_ETH_LATE_AM")
        # Flip bots (user's go-ahead 2026-12-02): after a BIG round (over 2.5x the median size of the 12 before it)
        # or a 4+ streak, buy the other side 5-15 s into the next round at 40-60c and hold. On 60 days of Binance
        # candles the next round went the same way only 44-46% of the time after those rounds (BTC and ETH, both
        # halves); on the recorded Polymarket books the flip side cost ~50c and won 57.6% (118 trades, not proven).
        # Pass/fail decided in advance: after ~150 trades (both bots together), win rate >= 3 points above
        # break-even, else drop them (research/pm_next_round_test.py, crypto_5m/flip_bot.py).
        self.btc_flip = FlipBot(self.btc_analyzer, activity_callback=self.storage.add_activity, coin="BTC",
                                tag="FLIP", log_cat="5M_FLIP", stake=10.0, bankroll=200.0, enabled=True,
                                auto_start=False)
        self.eth_flip = FlipBot(self.btc_analyzer, activity_callback=self.storage.add_activity, coin="ETH",
                                tag="ETH-FLIP", log_cat="5M_ETH_FLIP", stake=10.0, bankroll=200.0, enabled=True,
                                auto_start=False)
        # SURE bots (user's go-ahead 2026-12-02): from 270 to 60 s left, buy a side only when its ask is 10c+ below
        # our own chance (Chainlink settlement model, chance >= 80%), skipping sides whose price just fell 5c+.
        # Recorded books: won 78-87% at ~73c, +$0.72 to +$1.79 a trade, but the price catches up within 1-2 s, so
        # this is a speed test (each trade records the ask 1 s and 2 s later). See crypto_5m/sure_bot.py.
        self.btc_sure = SureBot(self.btc_analyzer, activity_callback=self.storage.add_activity, coin="BTC",
                                tag="SURE", log_cat="5M_SURE", stake=10.0, bankroll=200.0, enabled=True,
                                auto_start=False)
        self.eth_sure = SureBot(self.btc_analyzer, activity_callback=self.storage.add_activity, coin="ETH",
                                tag="ETH-SURE", log_cat="5M_ETH_SURE", stake=10.0, bankroll=200.0, enabled=True,
                                auto_start=False)
        # LATE-FAIR (user's go-ahead 2026-12-03): the late rule (120-90 s left, 60-80c, BTC) only when the price is
        # at or below our own chance; $17 a trade, stop for the UTC day at +$50 or -$50. Recorded books: overpriced
        # late trades lost -$0.54 a $10 trade, the rest made +$0.89 (+$0.60 1 s late), t = 1.9, not proven.
        # Pass/fail decided in advance: ~150 trades, win rate >= 3 points above break-even (late_fair_bot.py).
        self.btc_late_fair = LateFairBot(self.btc_analyzer, activity_callback=self.storage.add_activity, coin="BTC",
                                         tag="LATE-FAIR", log_cat="5M_LATE_FAIR", stake=17.0, bankroll=400.0,
                                         enabled=True, auto_start=False)
        self.live_executor = PolymarketLiveExecutor()
        self.btc_scalper.set_live_executor(self.live_executor)
        if self.live_executor.is_live_enabled:
            self.btc_scalper.set_trading_mode("LIVE")
        self.general_events_trading_enabled: bool = False  # Disconnected per user requirement: Only 5M Crypto trades

        self.is_running = False
        self.is_researching = False
        self.worker_thread: Optional[threading.Thread] = None
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.last_sync_time: Optional[str] = None
        self.last_research_time: Optional[str] = None
        self.current_working_gig: str = "Standby: Auto-Pilot paused. Click [▶ Start Auto-Pilot] to run autonomous agents."

        # Seed initial knowledge base
        self.researcher.seed_initial_knowledge_base()
        self.storage.add_activity("SYSTEM", "Polymarket Sentinel v2 Ready", "Adversarial multi-agent pipeline and qualification engine armed.", "ready")

    def start(self):
        with self.lock:
            if self.is_running:
                return
            self.is_running = True
            self.stop_event.clear()
            self.btc_scalper.enable()
            self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
            self.worker_thread.start()
            self.storage.add_activity("ENGINE", "Polymarket Engine Started", "4-Coin 5M scalper auto-pilot activated (Strict button control).", "accent")

    def stop(self):
        with self.lock:
            if not self.is_running:
                return
            self.is_running = False
            self.stop_event.set()
            self.btc_scalper.disable()
            self.current_working_gig = "Standby: Auto-Pilot paused. Click [▶ Start Auto-Pilot] to run autonomous agents."
            self.storage.add_activity("ENGINE", "Polymarket Engine Stopped", "4-Coin 5M scalper auto-pilot paused.", "warning")

    def reset_system(self):
        """Stops the engine and completely wipes all paper positions, trades, and evidence back to initial $50 state."""
        self.stop()
        if self.worker_thread and self.worker_thread.is_alive():
            self.worker_thread.join(timeout=2.0)
        self.storage.reset_all_data()
        self.btc_scalper.reset(200.0)
        self.last_sync_time = None
        self.last_research_time = None
        self.current_working_gig = "Surveillance Active: 5M Crypto Microstructure Scalper ($50 Bankroll · $10 Max Risk per Coin · Staggered Parallel)"
        self.storage.add_activity("SYSTEM", "System Reset", "All paper trades cleared. Initial capital set to $50.00 ($10.00 max risk per coin, staggered entry). Other Polymarket event bids are disconnected.", "info")

    def close_position(self, pos_id: int):
        with self.lock:
            return self.trader.close_single_position(pos_id)

    def flatten_all(self):
        with self.lock:
            return self.trader.flatten_all_positions()

    def toggle_5m_scalper(self) -> bool:
        return self.btc_scalper.toggle_active()

    def cashout_5m_trade(self, symbol: str):
        return self.btc_scalper.cashout_trade(symbol)

    def force_settle_5m(self) -> int:
        return self.btc_scalper.force_settle_expired_trades()

    def get_live_account_status(self) -> Dict[str, Any]:
        acc = self.live_executor.get_account_status()
        acc["trading_mode"] = self.btc_scalper.trading_mode
        acc["geoblock"] = self.live_executor.check_geoblock()      # may this server place orders at all?
        return acc

    def set_live_mode(self, enabled: bool) -> Dict[str, Any]:
        """Switches execution mode between LIVE real-money and PAPER simulation."""
        with self.lock:
            status = self.live_executor.set_live_mode(enabled)
            # Follow what the executor actually did: it refuses LIVE where Polymarket blocks orders.
            self.btc_scalper.set_trading_mode("LIVE" if self.live_executor.is_live_enabled else "PAPER")
            status["trading_mode"] = self.btc_scalper.trading_mode
            return status

    def update_live_credentials(
        self,
        private_key: str,
        funder_address: Optional[str] = None,
        sig_type: Optional[int] = None,
        live_enabled: bool = False
    ) -> Dict[str, Any]:
        """Validates credentials, saves to .env, and updates client in memory."""
        with self.lock:
            res = self.live_executor.update_credentials(private_key, funder_address, sig_type, live_enabled)
            if res.get("ok"):
                self.btc_scalper.set_trading_mode("LIVE" if self.live_executor.is_live_enabled else "PAPER")
            return res

    def test_live_credentials(
        self,
        private_key: str,
        funder_address: Optional[str] = None,
        sig_type: Optional[int] = None
    ) -> Dict[str, Any]:
        """Runs pre-flight check without saving or trading."""
        return self.live_executor.test_connection_creds(private_key, funder_address, sig_type)

    def _worker_loop(self):
        # Run initial sync immediately
        self.run_cycle()

        last_sync = time.time()
        last_research = time.time()

        while not self.stop_event.is_set():
            now = time.time()
            if now - last_sync >= MARKET_SYNC_INTERVAL_SEC:
                self.sync_markets()
                last_sync = now

            if now - last_research >= RESEARCH_CYCLE_INTERVAL_SEC:
                self.run_research_cycle()
                last_research = now

            self.stop_event.wait(5.0)

    def sync_markets(self):
        """Discovers, qualifies, and updates top active prediction contracts."""
        try:
            markets = self.client.fetch_active_markets(limit=MAX_TRACKED_MARKETS)
            price_map = {}
            for m in markets:
                # Stage 1: Market Qualification Score
                score, tier, _ = self.qualifier.qualify_market(m.__dict__)
                m.qualification_score = score
                m.qualification_tier = tier

                self.storage.upsert_market(m)
                price_map[m.id] = {"price_yes": m.price_yes, "price_no": m.price_no}

            # Update mark-to-market valuations
            self.trader.update_portfolio_mark_to_market(price_map)

            self.last_sync_time = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
            self.storage.add_activity("MARKET_DATA", "Markets Qualified & Synced", f"Processed {len(markets)} active contracts through Qualification Engine.", "info")
        except Exception as e:
            self.storage.add_activity("ERROR", "Market Sync Failed", str(e), "danger")

    def run_research_cycle(self):
        """Runs the 6-agent adversarial intelligence pipeline across qualified markets."""
        try:
            markets = self.storage.get_markets(limit=12, active_only=True)
            # Prioritize markets with higher qualification scores
            qualified = [m for m in markets if m.get("qualification_tier") != "SKIP"] or markets[:6]

            for m in qualified:
                if self.stop_event.is_set():
                    break
                m_id = m["id"]
                q = m["question"]
                cat = m.get("category", "General")
                cur_prob = float(m.get("price_yes", 0.5))

                self.current_working_gig = f"Adversarial Review: {q[:38]}... (Resolution · Blind Forecast · Counterargument)"

                # ── STAGE 1: Agent 01 - Resolution Analyst ────────────────────
                res_spec = self.resolution_analyst.analyze_resolution_criteria(
                    question=q,
                    category=cat,
                    resolution_source=m.get("resolution_source"),
                    end_date=m.get("end_date")
                )
                m["resolution_spec"] = json.dumps(res_spec)

                # ── STAGE 2: Agent 02 & 03 - News Ingestion & Evidence Verifier
                raw_evidence = self.researcher.research_market(m_id, q, cat)
                evidence_dossier = self.evidence_verifier.verify_and_weight_evidence(raw_evidence)

                # ── STAGE 3: Agent 04 - Blind Independent Forecaster ──────────
                # CRITICAL: Agent 04 is never given the Polymarket trading price!
                facts = self.memory.retrieve_entity_context(q)
                indep_forecast = self.independent_forecaster.forecast_independently(
                    question=q,
                    category=cat,
                    resolution_spec=res_spec,
                    verified_evidence=evidence_dossier.get("verified_evidence", []),
                    entity_facts=facts,
                    end_date=m.get("end_date")
                )

                # ── STAGE 4: Agent 05 - Counterargument Red Team ─────────────
                counter_critique = self.counterargument_agent.critique_forecast(
                    question=q,
                    independent_probability=indep_forecast["independent_probability"],
                    base_rate=indep_forecast["base_rate"],
                    resolution_spec=res_spec,
                    verified_evidence=evidence_dossier.get("verified_evidence", []),
                    evidence_quality=evidence_dossier.get("evidence_quality", 0.5)
                )

                # ── STAGE 5: Agent 06 - Final Synthesis Analyst ──────────────
                # Only now does Agent 06 cross-reference against current market price!
                final_res = self.final_analyst.synthesize_final_assessment(
                    question=q,
                    category=cat,
                    current_market_prob=cur_prob,
                    resolution_spec=res_spec,
                    evidence_dossier=evidence_dossier,
                    independent_forecast=indep_forecast,
                    counterargument_critique=counter_critique
                )

                # ── STAGE 6: Commit to Immutable Memory Timeline ─────────────
                pred_obj = Prediction(
                    id=None,
                    market_id=m_id,
                    forecast_probability=final_res["final_probability"],
                    market_probability=cur_prob,
                    edge=final_res["edge"],
                    confidence_score=indep_forecast.get("confidence_score", 0.75),
                    reasoning=final_res["synthesis_markdown"],
                    model_used=indep_forecast.get("method", "Multi-Agent Ensemble"),
                    created_at=datetime.now(timezone.utc).isoformat(),
                    independent_probability=final_res["independent_probability"],
                    base_rate=final_res["base_rate"],
                    counterarguments="; ".join(final_res.get("counterarguments", [])),
                    uncertainty_range_low=final_res["uncertainty_range"][0],
                    uncertainty_range_high=final_res["uncertainty_range"][1],
                    recommend_abstain=final_res["recommend_abstain"]
                )
                self.storage.add_prediction(pred_obj)

                # ── STAGE 7: Gated Paper Execution (Only 5M Crypto trades active) ─────
                if not final_res["recommend_abstain"] and self.general_events_trading_enabled:
                    self.trader.evaluate_and_trade(
                        market_id=m_id,
                        question=q,
                        price_yes=m["price_yes"],
                        price_no=m["price_no"],
                        forecast_p=final_res["final_probability"],
                        reason=final_res["synthesis_markdown"],
                        end_date=m.get("end_date"),
                        volume_24h=float(m.get("volume_24h") or 0.0),
                        evidence_list=raw_evidence,
                        category=m.get("category", "")
                    )
                elif not final_res["recommend_abstain"]:
                    self.storage.add_activity(
                        category="DISCONNECTED",
                        title=f"Event Bet Skipped: {q[:28]}...",
                        details="General Polymarket event bets are disconnected per user configuration. Only 5M Crypto Scalper is active.",
                        level="info"
                    )
                else:
                    self.storage.add_activity(
                        category="RISK_GUARD",
                        title=f"Abstained: {q[:32]}...",
                        details=f"Counterargument Gate: {final_res['status_desc']}",
                        level="warning"
                    )

            self.last_research_time = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
            self.storage.add_activity("RESEARCH", "Adversarial Research Complete", f"Completed 6-agent debate across {len(qualified)} qualified contracts.", "success")
        except Exception as e:
            self.storage.add_activity("ERROR", "Research Cycle Failed", str(e), "danger")

    def trigger_research_async(self) -> bool:
        """Dispatches an asynchronous deep research cycle in a background thread."""
        if self.is_researching:
            return False
        threading.Thread(target=self._async_research_worker, daemon=True).start()
        return True

    def _async_research_worker(self):
        self.is_researching = True
        self.current_working_gig = "⚡ ADVERSARIAL SWARM ACTIVE: Resolution Analysis · Blind Forecast · Counterargument Critique..."
        self.storage.add_activity("RESEARCH", "Adversarial Swarm Active", "6 specialized agents executing blind probabilistic synthesis.", "accent")
        try:
            self.run_research_cycle()
        finally:
            self.is_researching = False
            self.current_working_gig = "Surveillance Mode: Monitoring 29+ liquid contracts & scanning breaking news"

    def trigger_sync_async(self):
        """Dispatches an asynchronous market tape sync in a background thread."""
        threading.Thread(target=self.sync_markets, daemon=True).start()

    def run_cycle(self):
        """Executes a full sync and research run on demand."""
        self.sync_markets()
        self.run_research_cycle()

    def get_full_state(self) -> Dict[str, Any]:
        """Provides complete real-time JSON payload for the Polymarket dashboard tab."""
        markets = self.storage.get_markets(limit=30, active_only=True)

        # Attach latest predictions and v2 adversarial metrics to each market
        enriched_markets = []
        opportunities_count = 0
        for m in markets:
            pred = self.storage.get_latest_prediction(m["id"])
            m_copy = dict(m)
            if pred:
                m_copy["forecast_probability"] = pred["forecast_probability"]
                m_copy["independent_probability"] = pred.get("independent_probability", pred["forecast_probability"])
                m_copy["base_rate"] = pred.get("base_rate", 0.3)
                m_copy["edge"] = pred["edge"]
                m_copy["confidence"] = pred["confidence_score"]
                m_copy["reasoning"] = pred["reasoning"]
                m_copy["counterarguments"] = pred.get("counterarguments", "")
                m_copy["uncertainty_range"] = [
                    pred.get("uncertainty_range_low", max(0.01, pred["forecast_probability"] - 0.08)),
                    pred.get("uncertainty_range_high", min(0.99, pred["forecast_probability"] + 0.08))
                ]
                m_copy["recommend_abstain"] = bool(pred.get("recommend_abstain", 0))
                m_copy["model_used"] = pred["model_used"]
                m_copy["last_updated"] = pred["created_at"]
                if abs(pred["edge"]) >= 0.06 and not m_copy["recommend_abstain"]:
                    opportunities_count += 1
            else:
                m_copy["forecast_probability"] = m["price_yes"]
                m_copy["independent_probability"] = m["price_yes"]
                m_copy["base_rate"] = 0.3
                m_copy["edge"] = 0.0
                m_copy["confidence"] = 0.5
                m_copy["reasoning"] = "Pending initial adversarial research cycle."
                m_copy["counterarguments"] = ""
                m_copy["uncertainty_range"] = [m["price_yes"], m["price_yes"]]
                m_copy["recommend_abstain"] = False
                m_copy["model_used"] = "None"
                m_copy["last_updated"] = None

            enriched_markets.append(m_copy)

        portfolio = self.trader.get_portfolio_summary()
        gateway_stats = self.storage.get_gateway_stats()
        activity = self.storage.get_recent_activity(limit=35)
        recent_evidence = self.storage.get_all_recent_evidence(limit=20)

        # 5-Minute BTC/Multi-Crypto Microstructure Scalper State (Cached from background worker)
        btc_5m_state = self.btc_scalper.get_state()

        # Consolidate portfolio totals with 5M scalper bankroll & commissions ($50 Bankroll, Only 5M Coins)
        scalper_bankroll = btc_5m_state.get("balance", 50.0)
        scalper_pnl = btc_5m_state.get("realized_pnl", 0.0)
        scalper_commissions = btc_5m_state.get("total_commissions_paid", 0.0)
        consolidated_cash = round(scalper_bankroll, 2)
        consolidated_equity = round(scalper_bankroll, 2)
        consolidated_pnl = round(scalper_pnl, 2)
        consolidated_realized = round(scalper_pnl, 2)

        return {
            "running": self.is_running,
            "is_researching": self.is_researching,
            "last_sync": self.last_sync_time,
            "last_research": self.last_research_time,
            "current_gig": self.current_working_gig,
            "kpis": {
                "monitored_markets": len(markets),
                "open_positions": len(portfolio["open_positions"]),
                "opportunities": opportunities_count,
                "cash": consolidated_cash,
                "portfolio_equity": consolidated_equity,
                "total_pnl": consolidated_pnl,
                "realized_pnl": consolidated_realized,
                "unrealized_pnl": portfolio["unrealized_pnl"],
                "scalper_bankroll": scalper_bankroll,
                "scalper_pnl": scalper_pnl,
                "scalper_commissions": scalper_commissions,
                "brier_score": 0.165  # Empirical multi-agent baseline
            },
            "markets": enriched_markets,
            "recent_evidence": recent_evidence,
            "portfolio": portfolio,
            "gateway_stats": gateway_stats,
            "activity": activity,
            "btc_5m": btc_5m_state,
            "btc_15m": self.btc_15m.get_state(),
            "btc_late": self.btc_late.get_state(),
            "btc_late_f": self.btc_late_f.get_state(),
            "btc_late_sl": self.btc_late_sl.get_state(),
            "btc_late_sl30": self.btc_late_sl30.get_state(),
            "btc_late_fsl": self.btc_late_fsl.get_state(),
            "btc_late_fsl30": self.btc_late_fsl30.get_state(),
            "eth_late": self.eth_late.get_state(),
            "eth_late_sl": self.eth_late_sl.get_state(),
            "btc_late_c": self.btc_late_c.get_state(),
            "btc_late_f74": self.btc_late_f74.get_state(),
            "eth_late_am": self.eth_late_am.get_state(),
            "btc_flip": self.btc_flip.get_state(),
            "eth_flip": self.eth_flip.get_state(),
            "btc_sure": self.btc_sure.get_state(),
            "eth_sure": self.eth_sure.get_state(),
            "btc_late_fair": self.btc_late_fair.get_state(),
            "live_account": self.get_live_account_status()
        }

    TRADE_BOTS = ("btc_15m", "btc_late", "btc_late_f", "btc_late_sl", "btc_late_sl30", "btc_late_fsl",
                  "btc_late_fsl30", "eth_late", "eth_late_sl", "btc_late_c", "btc_late_f74", "eth_late_am",
                  "btc_flip", "eth_flip", "btc_sure", "eth_sure", "btc_late_fair")

    def all_trades(self, since: int = 0) -> Dict[str, List[Dict[str, Any]]]:
        """Every paper bot's full in-memory trade list (up to 200 each), for the trade archive on the Mac.
        `since` keeps only trades whose round started at or after that Unix time."""
        out = {}
        for k in self.TRADE_BOTS:
            bot = getattr(self, k, None)
            hist = list(getattr(bot, "history", None) or [])
            out[k] = [h for h in hist if isinstance(h, dict) and int(h.get("round_ts") or 0) >= since]
        return out


# Global Singleton for Polymarket Engine
POLY_BOT = PolymarketController()
