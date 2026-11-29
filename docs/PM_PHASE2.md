# Phase 2: settlement first (2026-11-28)

Script: `research/pm_phase2.py` (check with swapped halves: `research/pm_phase2_check.py`).
Real order book: 541 BTC 5m rounds (475 round recorder Nov 22-27, 66 live recorder Nov 26-28). Entry decided
at 10 s, filled 1 s later at the best ask, book size checked (always enough for $10), taker fee on buys and
market sales, no fee on resting limit sells, official settlement, 95% intervals, halves in time order.

## 1. Exits on the current entry (297 trades, 541 opportunities)

| Model | Per trade (95%) | Halves | Per opportunity |
|---|---|---|---|
| Current (50% +30, 50% +45, late exit) | -$0.48 (-1.13 to +0.18) | -0.49 / -0.47 | -$0.26 |
| F hold to settlement | -$0.80 (-1.71 to +0.18) | -0.28 / -1.31 | -$0.44 |
| G 25% at +30%, hold 75% | -$0.62 (-1.37 to +0.21) | -0.27 / -0.97 | -$0.34 |
| H 50% at +30%, hold 50% | -$0.45 (-1.20 to +0.29) | -0.26 / -0.64 | -$0.25 |
| I 25% +30, 25% +45, hold 50% | -$0.40 (-1.17 to +0.40) | -0.14 / -0.67 | -$0.22 |
| J hold + BTC emergency exit | -$1.02 (-1.78 to -0.21) | -1.06 / -0.98 | -$0.56 |
| K 100% at +30% | -$0.11 (-0.81 to +0.56) | -0.24 / +0.03 | -$0.06 |

Profit-taking is not destroying an edge: held to settlement the entry loses the most. There is no edge to destroy.

## 2. Entry price segments (settlement; history 6,749 trades, intervals in brackets)

50-55c -$0.46 (-0.88/-0.06) · 55-60c -$0.50 (-0.91/-0.10) · 60-65c -$0.10 · 65-70c -$0.24 · 70-75c -$0.39 ·
75-80c -$0.79 (-1.55/-0.06) · 80-85c -$0.01. Win rate is below break-even (price + fee) in every segment; no
range is reliably mispriced. Real-book segments are too small (4-79 trades).

## 3. Direction, settlement only (real book, 541 opportunities)

A previous winner 49.2% won at 50.8c, -$0.49 · B other side 50.8% at 50.4c, -$0.18 · C first 10 s 56.8% at 58.5c,
-$0.46 · D previous winner + first 10 s 56.4% at 58.9c, -$0.77. No direction model has an edge.

## 4. Market calibration

Polymarket at 10 s: Brier 0.2379, log loss 0.6672 (coin flip 0.2500 / 0.6931); history 0.2329 / 0.6576 and
calibrated within ~2 points in every 10c bucket. Adding features (previous winner, previous move, first-10 s
move, price velocity, volatility, run of winners, time of day): fitted on the 1st half it beat the market on the
2nd (log loss 0.6735 vs 0.6817; 86 bets +$2.23, 95% -0.61 to +5.08); fitted on the 2nd half it lost to the market
on the 1st (0.6730 vs 0.6527; 211 bets +$0.20, -1.28 to +1.73) and the weights flipped. Not robust. Only steady
signs: previous winner slightly positive, long runs of the same winner negative; too weak to bet. Book imbalance,
Binance flow and the Binance-Chainlink gap: 79 bets +$1.20 (-1.74 to +4.45), nothing reliable. Polymarket
aggressive flow: only 66 rounds, not testable yet. The history's "+$0.67 a bet" is not trusted: its minute
prices are last-trade samples that can predate the first 10 s, and are not executable asks.
