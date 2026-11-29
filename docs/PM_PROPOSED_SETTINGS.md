# Proposed trend-bot settings: backtest (2026-11-28)

Scripts: `research/pm_proposed_grid.py` (all cached rounds, minute prices + 1-second BTC candles) and
`research/pm_proposed_ws.py` (real best bid/ask from the live recorder). Data: 13,598 five-minute rounds
(48 days) and 6,660 fifteen-minute rounds (71 days). $10 (5M) / $20 (15M) a trade, taker fee, 1c spread.

## Result

- **0 of 288 settings made money**, on 5M or on 15M, in either half of the data.
- The only change that helped on both timeframes and in both halves: **previous winner + momentum**
  (buy only if BTC moved the same way since the round opened). Loss per trade roughly halved
  (5M -$1.33 -> -$0.68, 15M -$2.41 -> -$1.54), with about half as many trades. Still a loss.
- 50-65c instead of 50-85c: slightly worse (5M -$1.54, 15M -$2.48).
- TP 25% / 40%: slightly worse than 30% / 45%. Dynamic stop at -40% / -50%: about +$0.03 a trade (nothing).
- Volatility filter: slightly worse. (The live check is already volatility-adjusted; "$28" was that day's band.)
- Timing 10 / 15 / 30 s: no steady winner. The minute data cannot separate them well; on the real book (275
  rounds) 10 s looked best and 15 s worst, within luck.
- Settings picked as best on the first half got worse on the second half (5M -$0.50 -> -$0.62,
  15M -$1.41 -> -$2.00): normal luck fading.
- Day plan: the daily loss limit caps bad days (worst day about -$30 to -$50 instead of -$290 to -$400), but
  every version still loses money per day. The cool-down on or off makes little difference.

Absolute per-trade numbers from minute prices are rough (they buy at the first price recorded after the
entry time). The real order book put the current rule at about -$0.56 a $10 trade (91 trades, +/- $1.29).
