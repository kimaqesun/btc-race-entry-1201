# btc-race-entry-1201

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/kimaqesun/btc-race-entry-1201/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/kimaqesun/btc-race-entry-1201/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

A two-leg cbBTC trading bot for make.fun's 24-hour BTC race. It trades paper
money against a replay of on-chain cbBTC/USDC prices, one 1-minute bar at a
time, long only, starting from 1,000 USDC. Pure standard-library Python on
the kit's `agent-fun/bars-replay/v1` shim: no network, no clock, no
environment reads, fully deterministic.

## Strategy

One position at a time, two causal entries. A round trip in this replay
costs roughly 20-26 bps in fees, modelled slippage and pool impact, while
one-minute noise is only ~7 bps — so only multi-hour setups can pay for
themselves, and the bot trades rarely (5 fills on the dev window).

- **Washout leg (priority).** Buy a real washout: the close at least ~180 bps
  under its 360-bar high and ~40 bps under its 240-bar EMA, with the fall
  pausing. Two tranches of 50% of equity; the second only if the washout
  deepens another ~40 bps. Exit on a trailing stop that arms at +80 bps
  (give-back 110 bps), a +300 bps target (about twice the washout depth
  that triggered the entry), a -160 bps stop, or after 800 bars.
- **Breakout leg (fallback).** In an uptrend (close above the slow EMA), buy
  a fresh 120-bar high carried by a strong 30-bar pulse of at least ~40 bps,
  sized at 75% of equity. Exit on a wide 200 bps trailing stop, a -100 bps
  stop, or after 360 bars (6 hours). The wide trail is the point: on this
  dev window a 75 bps trail chopped a good ride into losing round trips,
  while anything from 120 to 400 bps gives the same result.
- **Risk rules.** No fresh entries in the window's tail (last 120 bars for
  the washout leg, 60 for the breakout leg), a 30-bar cooldown after every
  exit, buys capped at 300 bps of slippage from the latest close, exits at
  1200 bps so a gapping open can never trap a position.

On the published dev window the offline replica of the fill model scores
this configuration at **+24.96 USDC** net PnL: 5 trades, maximum drawdown
0.82%, +13.05 USDC in the first half and +12.52 USDC in the second, and
+22.50 USDC with every fee doubled. For comparison, buy-and-hold scores
+21.97 USDC on the same window, and the previous race's parameters score
-5.21 USDC here — the numbers above were re-derived for this window
instead of copied.

## Run it

Grade the bot on the dev window with the competition kit:

```sh
node cli/makefun.mjs grade-local --kit <unpacked kit dir> --bot . --driver process
```

Or speak the protocol by hand: the harness sends `hello`, one `batch` per
minute and `done` as newline-delimited JSON on stdin, and the bot answers
each batch with one reply on stdout.

```sh
python3 -P -s main.py
```

## Layout

- `main.py` - the bot: strategy, risk rules and the protocol callbacks.
- `vendor/makefun_bars.py` - the kit's Python SDK shim, byte for byte as
  published (excluded from authorship by the competition's own rules).

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>
