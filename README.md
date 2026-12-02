# make-fun-btc-scalp-race-20261202

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/arunanala65-spec/make-fun-btc-scalp-race-20261202/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/arunanala65-spec/make-fun-btc-scalp-race-20261202/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A 1-minute-bar scalp bot for CBBTC vs USDC on the bars-replay/v1 harness: an EMA(30/120) trend core with asymmetric hysteresis (enter at +2 bps gap, de-risk to 15% at -25 bps) walked in ~$150 slices (small slices pay far less pool price impact than full-size orders), Wilder RSI(7) dip buys, SMA-directed pacing churn with a pace-aware hard floor that guarantees the 20-trade race bar in any 240-bar window, and a 10% drawdown brake. Long only, deterministic, Python 3.13 standard library plus the vendored make.fun shim.

## Run it

```sh
python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=ce51ph37&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
