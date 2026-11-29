# Crypto Sentinel V2: edge discovery and validation (2026-11-28)

Implements steps 1 to 4 of the V2 specification's implementation order (audit and baseline reproduction,
Engine A debug and engine isolation, excursion analysis, exit tests) plus the candidate research profile
and the risk-filter ablation it asks for. Paper only. No live trading, no credentials, no production
default changed. Every number below comes from `research/crypto_backtest_v2.py` on the local 1-minute
Binance USDT-M history; the per-run reports, JSON and per-trade CSVs are in `research/out/crypto_v2/`
(12 coins) and `research/out/crypto_v2_11coin/` (11 coins, full history).

## 1. Repository audit

| Component | Location | Verified behaviour |
|---|---|---|
| Universe, loop timing | `crypto_sentinel/config.py` (REAL_PRIME_SYMBOLS), `controller.py:71` | 12 coins; position management every 5 s; screener every 30 s; signals on M5 with M15 and H1 context |
| Engine A | `crypto_sentinel/engines/ict_engine.py` | V1 kept as `ICTLiquidityEngineV1`; debugged V2 is `ICTLiquidityEngine` (section 3) |
| Engine B | `engines/momentum_engine.py` | H1 EMA20/50, M15 agreement, M5 EMA20 pullback, two-bar breakout |
| Engine C | `engines/liquidation_engine.py` | 10-bar M15 range sweep, volume > 1.8x, close back inside. Wick volume only: no liquidation or open-interest data exists on disk |
| Arbitration, risk, OMS | `arbitration.py`, `risk_engine.py`, `order_manager.py` | As the spec summarised. Risk engine and OMS now also read `max_positions` and `t1_fraction` from the active profile (defaults unchanged: 3 and 0.5) |
| V2 research profile | `config.py` `STRATEGY_PROFILES["V2_RESEARCH"]` | 0.25% risk, $4 cap, 1R/2R, 30/70, max 2 positions, 1.5% daily lock. Not the default |

**Data on disk.** `real_data/market_history.db`, table `binance_1m`: complete 1-minute bars 2026-05-24 to
2026-11-23 for 11 coins; HYPEUSDT only from 2026-09-24. No trades, order book, funding (used elsewhere), open
interest or liquidation history, so the order-flow experiments in spec section 03 cannot be run honestly.

**Discrepancy found.** The simulator starts trading only once every loaded coin has history. With HYPE in the
universe the "six-month" 12-coin report (`docs/CRYPTO_BACKTEST_RESULTS_12COIN_SEP_NOV.md`) actually trades
**56 days** (2026-09-27 to 2026-11-23). The 11-coin report trades 179 days. Every run below prints its
effective window.

## 2. Baseline reproduction (stage 1)

| Run | Reported | Reproduced (`baseline_v1`) |
|---|---|---|
| 12 coins, 56 days | 699 trades, net -256.67, PF 0.64, win 66.0%, DD 27.23% | 694 trades, net -257.48, PF 0.64, win 66.0%, DD 27.23% |
| 11 coins, 179 days | 1735 trades, net -563.84, PF 0.61, win 65.9%, DD 58.07% | 1730 trades, net -564.32, PF 0.61, win 65.9%, DD 58.07% |

The 5-trade difference is the window end: the reported runs ended at the hour they were launched on
2026-11-23, the research runs end at 2026-11-23 00:00 UTC so that all experiments are comparable. Engine A V1
emitted 15 signals and 0 trades on 12 coins, confirming the "zero trades" verdict.

## 3. Engine A: debug before redesign

Cause of the zero trades, confirmed by reading the code and by synthetic fixtures (`tests/test_crypto_v2.py`):

- V1 took its reference range from the last 15 M15 bars, which cover the same minutes as the 10 M5 bars it
  searched for the sweep. A low inside that overlap cannot be below a range that contains it, so a sweep could
  only sit in the newest 1 to 3 M5 bars.
- The structure shift, the fair value gap and the retracement all had to occur inside the last 3 to 4 bars too.
  A sweep in the last 2 bars followed by a 3-bar displacement and a pullback bar needs 5 or more bars. The
  conditions could not be true at the same time. The old unit test used `if opp:` and passed with no signal.

V2 keeps the same six steps and lets them happen in order across the last 12 closed M5 bars, with the reference
range taken from the 16 M15 bars that closed before that window. It counts every stage (sweep, MSS, FVG,
retrace, invalidated, stale touch, confirmed) and records the first failing stage. No filter was added.

Stage counts, 12 coins, 56 days, both sides (195,120 evaluations per side):

| Stage | Long | Short |
|---|---|---|
| sweep of reference low/high | 54,192 | 45,746 |
| structure shift after the sweep | 12,123 | 10,321 |
| gap in the displacement leg | 10,118 | 8,706 |
| first retrace into the gap | 5,186 | 4,283 |
| invalidated (close through 50%) | 3,131 | 2,624 |
| confirmed signal | 991 | 837 |

The debugged engine fires. It does not have an edge (section 5).

## 4. Trading economics (spec section 02, measured)

Per trade on the baseline, 11 coins: average risk about $3.60, fees about $0.23 (0.05% taker per side on a
notional of roughly $700), so costs are about 0.06R per side and 0.13R per round trip including slippage. The
baseline's maximum gross reward is 0.6R against a 1R loss, so it needs a 62.5% gross win rate before costs. It
achieves 66% and still loses: the measured net expectancy is -0.14R per trade.

## 5. Experiment matrix (stage 2)

Costs: 0.05% taker per side plus 0.02% slippage per fill unless marked zero-fee. Twenty random-direction
controls per run keep the entries (time, coin, stop width, size) and flip a coin for direction. "reach 1R / 2R"
is the share of entries that reach that R multiple before the initial stop within 4 hours, independent of the
exit rule.

### 11 coins, 179 days (2026-05-27 to 2026-11-23)

| experiment | trades | win | gross $ | fees $ | net $ | PF | avg R | max DD | 2nd-half PF | random p95 $ | reach 1R / 2R |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline_v1 (A v1, B, C; Fast Scalper) | 1730 | 65.9% | -169 | 395 | -564 | 0.61 | -0.143 | 58.1% | 0.55 | -428 | 39% / 17% |
| zero_fee_v1 (diagnostic) | 3648 | 69.3% | -58 | 0 | -58 | 0.98 | -0.005 | 19.5% | 0.96 | +100 | 42% / 19% |
| a_v2_only | 1123 | 66.0% | +4 | 264 | -259 | 0.73 | -0.078 | 27.6% | 0.73 | -242 | 31% / 10% |
| b_only | 1638 | 67.1% | -129 | 384 | -514 | 0.63 | -0.129 | 52.8% | 0.53 | -455 | 39% / 19% |
| c_only | 950 | 62.9% | -128 | 261 | -388 | 0.57 | -0.153 | 39.7% | 0.63 | -314 | 42% / 16% |
| abc_v2 (A v2, B, C) | 1815 | 66.2% | -175 | 401 | -576 | 0.61 | -0.139 | 58.9% | 0.54 | -479 | 37% / 16% |
| abc_v2_zero_fee (diagnostic) | 2953 | 69.2% | -182 | 0 | -182 | 0.93 | -0.019 | 28.5% | 0.88 | +83 | 37% / 16% |
| exit_fixed_2r (one target, full size) | 1762 | 37.9% | -7 | 450 | -457 | 0.79 | -0.100 | 50.6% | 0.71 | -497 | 37% / 15% |
| exit_1r_2r_3070 (candidate exits, baseline risk) | 1654 | 46.7% | -54 | 419 | -473 | 0.75 | -0.111 | 49.7% | 0.70 | -518 | 38% / 16% |
| candidate_v2 (V2_RESEARCH profile) | 1634 | 50.9% | -59 | 306 | -365 | 0.72 | -0.116 | 37.2% | 0.70 | -291 | 36% / 15% |
| candidate_v2_zero_fee (diagnostic) | 2441 | 63.7% | +64 | 0 | +64 | 1.03 | +0.011 | 8.0% | 0.97 | +179 | 37% / 16% |

### 12 coins, 56 days (2026-09-27 to 2026-11-23)

| experiment | trades | win | gross $ | fees $ | net $ | PF | avg R | max DD | 2nd-half PF | random p95 $ | reach 1R / 2R |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline_v1 | 694 | 66.0% | -55 | 202 | -257 | 0.64 | -0.127 | 27.2% | 0.50 | -210 | 40% / 17% |
| zero_fee_v1 | 1365 | 70.5% | +34 | 0 | +34 | 1.03 | +0.007 | 12.3% | 0.99 | +141 | 42% / 19% |
| a_v2_only | 420 | 64.5% | +1 | 105 | -105 | 0.73 | -0.072 | 11.6% | 0.82 | -79 | 30% / 10% |
| b_only | 585 | 63.9% | -118 | 155 | -274 | 0.57 | -0.161 | 29.0% | 0.50 | -194 | 38% / 16% |
| c_only | 452 | 65.9% | +8 | 159 | -151 | 0.69 | -0.107 | 16.7% | 0.56 | -147 | 46% / 21% |
| abc_v2 | 705 | 65.2% | -89 | 193 | -283 | 0.60 | -0.137 | 29.9% | 0.57 | -150 | 36% / 16% |
| abc_v2_zero_fee | 1500 | 71.6% | +64 | 0 | +64 | 1.04 | +0.011 | 8.4% | 1.08 | +113 | 40% / 18% |
| exit_fixed_1r | 599 | 41.7% | -166 | 152 | -318 | 0.60 | -0.184 | 32.8% | 0.65 | -117 | 35% / 16% |
| exit_fixed_1_5r | 616 | 39.1% | -102 | 165 | -267 | 0.68 | -0.148 | 29.3% | 0.74 | -114 | 35% / 15% |
| exit_fixed_2r | 738 | 40.9% | +71 | 213 | -141 | 0.86 | -0.061 | 19.4% | 0.92 | -90 | 38% / 17% |
| exit_1r_2r_3070 | 644 | 45.7% | -168 | 163 | -331 | 0.61 | -0.179 | 34.4% | 0.55 | -155 | 35% / 15% |
| candidate_v2 | 595 | 48.2% | -90 | 118 | -208 | 0.63 | -0.169 | 24.5% | 0.71 | -91 | 36% / 16% |
| candidate_v2_no_stagnation (ablation) | 314 | 45.2% | -73 | 58 | -131 | 0.68 | -0.181 | 15.8% | 0.86 | -6 | 32% / 13% |
| candidate_v2_zero_fee | 932 | 62.7% | +12 | 0 | +12 | 1.01 | +0.002 | 6.2% | 1.02 | +127 | 39% / 18% |

No run passes any of the spec's gates (net PF 1.30, second-half PF 1.20, positive expectancy, drawdown
below 10%, credible outperformance of random direction). Breakdowns by coin, month, regime, session,
direction, exit and BTC trend are in each run's `.txt`.

## 6. What the measurements say

1. **The entries carry no directional information.** With fees and slippage set to zero, every engine
   combination has a profit factor between 0.93 and 1.04, and the 95th percentile of the random-direction
   controls is above the strategy in every zero-fee run. Flipping a coin for direction does as well as the
   signals. The 66% win rate is produced by the exit asymmetry (0.4R and 0.8R targets against a 1R stop),
   not by prediction.
2. **Excursion confirms it.** Only 37% to 42% of entries reach 1R before the initial stop within four hours,
   15% to 19% reach 2R, median adverse excursion is about 0.9R, and the stop is hit within four hours on
   44% to 48% of entries. A 1R target with a 1R stop needs more than 50% plus costs. Engine A V2 has the
   weakest profile of the three (31% reach 1R, 10% reach 2R).
3. **Costs then decide the sign.** Fees and slippage take 0.10R to 0.14R per trade. Gross is near zero, so
   every costed run is negative. This matches the spec's arithmetic and its warning that larger targets,
   capital or leverage cannot repair a negative percentage expectancy.
4. **No exit rule fixes it.** A single 2R target has the best costed profit factor (0.79 on 11 coins, 0.86
   on 12) and still loses money. The candidate's 1R/2R 30/70 split, on the baseline risk or inside the full
   V2 profile, is also negative, and its lower win rate (46% to 51%) removes the one thing the baseline had.
5. **The candidate profile does not pass.** It loses less in dollars because it risks less and holds fewer
   positions (net -365 against -564 on 11 coins), not because the trades are better: average net R is
   -0.116 against -0.143. Removing the stagnation stop and swap (ablation) changes the dollars, not the sign.
6. **Engine A after the debug is a working detector, not an edge.** 1,123 trades alone over 179 days, gross
   +$4, net -$259. The one positive costed cell in the matrix (Engine A with a 2R target on 12 coins, 141
   trades, PF 1.17, +$27) does not survive the longer 11-coin window (343 trades, PF 0.80, -$69). It is noise.
7. **The six-month 12-coin history was two months.** Any future run must report the effective window; the
   research script now prints it and stores it in the JSON.

## 7. Decision record

| Item | Decision | Reason |
|---|---|---|
| Engine A (ICT liquidity) | Code retained (debugged, tested, instrumented). **Rejected as an edge.** | Fires now; gross expectancy zero; worst excursion profile |
| Engine B (momentum pullback) | **Rejected** as currently defined | Largest trade count, negative gross before costs, below random in zero-fee runs |
| Engine C (liquidation sweep) | **Rejected** as currently defined | Wick volume is not a liquidation signal; negative gross before costs; no order-flow data on disk to test the real thing |
| Candidate research profile (V2_RESEARCH) | **Rejected** for promotion. Kept in config for paper forward tests only | Negative expectancy in every window; lower loss comes from smaller size, not better trades |
| Fast Scalper baseline | Unchanged, paper only | Reproduced; fails |
| Live trading, new credentials | Not enabled, not requested | Spec gates not met |

## 8. Known limitations of this study

- 1-minute bars with pessimistic intrabar ordering (stop before target). Finer data would only move results
  between "stop" and "target" inside the same minute, and the gross edge is zero before that question arises.
- Fills at the next 1-minute open plus 0.02% slippage; no latency beyond that, no partial fills, no maker
  modelling. A maker-first experiment is pointless while the zero-cost runs are already flat.
- Funding is not modelled (median hold under two hours).
- Regime features (ADX, ATR percentile, VWAP, volume z-score) and order-flow features (open interest,
  liquidations, aggressive imbalance) were not tested: the first because the entries show no edge to filter,
  the second because the data does not exist locally. Both are blockers for the spec's steps 5 and 6, not
  omissions to paper over.
- Probability calibration (spec step 6) was not attempted: with gross expectancy at zero there is nothing to
  calibrate. The confidence scores (0.83 to 0.91) are constants per engine, not probabilities.

## 9. Next action

Stop tuning exits, targets and risk on these three engines: all of that was measured and none of it changes
the sign. The only path that can still produce an edge is new entry information, added one feature at a time
against the `b_only` baseline (spec section 03) and judged on zero-fee gross expectancy against random
direction first, costs second. If no feature beats random on the 179-day window, the honest conclusion is that
this family of intraday rules has no edge on these coins at this cost level, and the paper bot stays a
monitoring tool.

## Run commands

```bash
python3 -m unittest tests.test_crypto_sentinel tests.test_crypto_v2
python3 -m research.crypto_backtest_v2 --list
python3 -m research.crypto_backtest_v2 --experiment baseline_v1
python3 -m research.crypto_backtest_v2 --experiment candidate_v2 --coins BTC,ETH,SOL,XRP,BNB,DOGE,ZEC,NEAR,SUI,ADA,LINK --out-dir research/out/crypto_v2_11coin
python3 -m research.crypto_backtest_v2 --summary --out-dir research/out/crypto_v2_11coin
```

Each run writes `<name>.txt` (report), `<name>.json` (summary, config hash, dataset hash, run id, controls,
gates) and `<name>_trades.csv` (one row per trade: signal id, engine, regime, session, BTC trend, direction,
fills, initial risk, fees, slippage, MFE/MAE in R, minutes to each R threshold and to the stop, exit reason).
