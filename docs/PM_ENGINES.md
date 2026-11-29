# Four research engines: first look on real order books (2026-11-28)

Script: `research/pm_engines.py`. Data: 219 BTC 5m rounds from the live recorder (every best bid/ask change of
both books, 286,648 executed trades with aggressive side), Nov 26-28. Taker fee, makers free, 1 s latency, $10.

| Test | Result |
|---|---|
| 0. First passage (55c -> 70c etc.) | Target hit before expiry 65-77% of the time, always a bit below the fair rate (buy at the ask, sell needs the bid). When never hit: about -$7.3 to -$8.4. Net: -$0.80 to +$0.05 a trade, no range reliably positive |
| 1. Contract scalping (200 settings, both sides, no previous winner) | 0 of 200 made money in both halves; average -$0.95 a trade, best -$0.07. Best on the 1st half (60 s, +30%, 120 s, DOWN) -> -$1.84 on the 2nd. Smaller targets lose more (each trade pays the spread and fees) |
| 2. Order flow (aggressive buy/sell over 1-30 s) | Predicts the next 5-30 s barely (correlation +0.04 to 0.00); the predicted move never beat the cost of a trade, so no trades. After mostly-buying, the UP mid moved -0.07c over 10 s: no follow-through, and moves are ~0.1c against a 1c spread |
| 3. Market making (upper bound, no queue) | The resting side earned about +0.1c a share by 5-60 s later and -0.1c by settlement: the 1c spread is eaten by prices moving against fills. Queue position and faster bots would make it worse |
| 4. Arbitrage (UP + DOWN) | Never: UP ask + DOWN ask was always above $1 (median 101c) and UP bid + DOWN bid always below (median 99c). Polymarket matches both sides in one book, so the gap is just the spread |

219 rounds is small; these are first looks. Collection for 10,000+ rounds needs ~35 days of continuous recording.
