# Extra per-trade variables: do they help? (2026-11-28)

Script: `research/pm_trade_variables.py`. Current local rule (previous winner, 10 s, 50-85c, limit sells at
+30% / +45%, last-minute exit). Data: 283 BTC 5m trades on the real order book (round recorder, ~2 s, with
book depth), 6,733 5m and 2,966 15m trades from minute-price history.

## Target touches (real order book)

- Touched +30% (TP1): 64.7% of trades; +45% (TP2): 48.4%. Median time to TP1 99 s, TP2 152 s.
- 41.7% of the rounds that closed against us touched TP1 first (so the idea is right: we do not need the
  final candle).
- But: both targets 48.4% of trades (+$3.57 avg), TP1 only 16.3% (+$0.85), no target 35.3% (-$6.66).
  Net -$0.49 a $10 trade (-$0.76 if held). Break-even needs about 53% of trades to hit both targets instead
  of 48% (about 5 more in every 100 trades).
- Why it does not add up: the contract price is a fair bet on BTC, so the chance of touching a target is tied
  to its distance. Close targets hit often but the trades that never hit them lose most of the stake. Targets
  change the shape of wins and losses; they do not create an edge.

## Variables (best third picked on the 1st half, judged on the 2nd half)

| Variable | Result |
|---|---|
| Previous 3 winners | no pattern |
| Previous-round BTC move / 1, 3, 5, 15-min momentum | no steady pattern; the one "pass" (15-min momentum against us, real book, ~30 trades) points the other way in the history: luck among 11 tries |
| Green/red candle share | no pattern |
| **BTC move in the current round at entry** | **the only steady one**: trades where BTC was already moving our way lost far less (5m -$0.42 vs -$1.33, 15m -$0.69 vs -$1.12, real book -$0.16 vs -$0.54), but still lost. Same as "previous winner + momentum" in the settings test |
| Polymarket book imbalance, Binance book imbalance, Binance buy/sell flow | no steady pattern (real book only, 283 trades) |
| All variables together (score) | real book: +$1.31 on the 1st half -> -$0.53 on the 2nd half (fitting luck); history: loses less, still loses |
