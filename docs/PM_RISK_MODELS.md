# Price-to-beat indicators and exit models A-E (2026-11-28)

Script: `research/pm_risk_models.py`. Entry: current rule (previous winner, 10 s, 50-85c, $10, limit sells at
+30% / +45%). Data: 184 BTC 5m trades on the real order book with Binance BTC every few seconds (round
recorder, Nov 22-27) and 6,749 5m trades from minute-price history (stops fire late there).

## How often trades come back (real book; history in brackets)

- Trades that were down 30% at some point: 60% of all trades; 41.8% of those recovered and won (25.7%).
- Winning trades that first dipped 30%: 38.7% (22.3%); 40%: 30.3% (16.8%); 50%: 24.4% (12.0%).

## Exit models (per $10 trade; all trades, real book / history)

| Model | Real book | Stop-outs that would have WON | History | vs A, history |
|---|---|---|---|---|
| A last minute under 30c | -$0.37 | 3 of 31 | -$1.33 | - |
| B stop at -30% | -$0.49 | 44 of 105 | -$1.27 | +$0.06 a trade |
| C stop at -50% | -$0.49 | 27 of 85 | -$1.31 | +$0.02 |
| D time-based stop | -$0.52 | 24 of 82 | -$1.32 | +$0.01 |
| E BTC win chance + time | -$0.28 | 15 of 72 | -$1.26 | +$0.08 |

E was the best in both data sets, by about $0.08-0.09 a trade: within luck on 184 real trades, and every model
still loses. Fixed stops cut many trades that would have won (B: 44 of 105).

## Win chance from BTC vs the price paid (at 10 s)

Real book: estimated 54% vs price 61c vs actually won 65%. History: 52% vs 60c vs 59.5%. The simple estimate
(distance from the open, volatility, time left) predicts worse than Polymarket's own price. In the history, the
6% of trades where the estimate was 5c+ above the price made +$0.17 a trade, but +$0.44 in the 1st half and
-$0.01 in the 2nd: not reliable.
