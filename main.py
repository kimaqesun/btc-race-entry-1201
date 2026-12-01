"""cbBTC two-leg rider for the make.fun BTC race (agent-fun/bars-replay/v1).

One position at a time, long only, on 1-minute bars of cbBTC/USDC. Every
decision is a pure function of the bars the harness has sent: no network,
no wall clock, no environment reads, so two runs on the same data answer
byte for byte the same.

Why two legs, and why these numbers, on this competition's dev window
(a strongly rising 24 hours, +287 bps, most of it in the first half):

* A round trip here costs roughly 20-26 bps in fees, modelled slippage and
  pool impact, while one-minute noise is only ~7 bps. Only multi-hour
  setups can pay for themselves, so the bot trades rarely (5 fills on the
  dev window) and only for moves of 150-300 bps.
* Leg one, the washout buy: the close at least 180 bps under its 360-bar
  high and 40 bps under its 240-bar EMA, with the fall pausing. A shallow
  dip in a rising market does not bounce far enough to cover costs, so the
  threshold is deep on purpose; a second tranche follows only if the
  washout deepens another 40 bps. The exit is a trailing stop that arms at
  +80 bps, a +300 bps target, a -160 bps stop, or an 800-bar time limit.
* Leg two, the breakout ride: in an uptrend (close above the slow EMA),
  buy a fresh 120-bar high carried by a 30-bar pulse of at least 40 bps,
  sized at 75% of equity. The trailing stop is a wide 200 bps: on the dev
  window a 75 bps trail chopped a good ride into losing round trips, while
  anything from 120 to 400 bps gives the same result, so 200 bps sits on a
  flat plateau rather than a sharp optimum. A -100 bps stop and a 360-bar
  (6-hour) maximum hold bound the loss.
* Shared risk rules: no fresh entries in the window's tail, a 30-bar
  cooldown after every exit, buys refused if they would fill more than
  300 bps from the latest close, exits allowed up to 1200 bps so a gapping
  open can never trap the position.

On the published dev window the offline replica of the fill model scores
this configuration at +24.96 USDC net PnL, 5 trades, 0.82% maximum
drawdown, +13.05 USDC in the first half and +12.52 USDC in the second,
and +22.50 USDC with every fee doubled. The same code with the previous
race's parameters scores -5.21 USDC on this window, which is why the
numbers above were re-derived here instead of copied.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
WINDOW_BARS = 1440          # the scored window is 1,440 one-minute bars
MIN_NOTIONAL = 1_000_000    # 1 USDC in quote units: the smallest buy allowed
BUY_SLIPPAGE_BPS = 300      # a buy that would fill worse than this is refused
SELL_SLIPPAGE_BPS = 1200    # exits are never trapped by a gapping open

# Shared
EMA_SLOW = 240              # the slow mean both legs measure against
COOLDOWN_BARS = 30          # bars to sit out after a position closes

# Washout leg
WASH_HIGH_WINDOW = 360      # the recent high the washout is measured from
WASH_DD_BPS = 180           # entry needs the close this far under that high
WASH_STRETCH_BPS = 40       # ... and this far under the slow EMA
WASH_STAB_BPS = 20          # ... with the decision bar not in free fall
WASH_FRAC = 0.50            # each tranche, as a share of equity when sent
WASH_MAX_TRANCHES = 2
WASH_STEP_BPS = 40          # the second tranche needs this much more washout
WASH_TP_BPS = 300           # hard target: about twice the washout depth
WASH_SL_BPS = 160           # hard stop
WASH_ARM_BPS = 80           # the trailing stop arms at this profit
WASH_TRAIL_BPS = 110        # ... and then allows this much give-back
WASH_MAX_HOLD = 800         # bars; after this the thesis has failed
WASH_NO_ENTRY_LAST = 120    # no fresh washout entries in the last 120 bars

# Breakout leg
BRK_WINDOW = 120            # a fresh high over this many bars
BRK_PULSE_WINDOW = 30       # the trailing pulse is measured over 30 bars
BRK_PULSE_BPS = 40          # ... and must be at least this strong
BRK_FRAC = 0.75
BRK_TRAIL_BPS = 200         # wide on purpose: let a good ride run 6 hours
BRK_SL_BPS = 100
BRK_MAX_HOLD = 360
BRK_NO_ENTRY_LAST = 60


class Ema:
    """Exponential moving average over the closes seen so far."""

    def __init__(self, period):
        self.period = period
        self.k = 2.0 / (period + 1.0)
        self.value = None
        self.count = 0

    def push(self, x):
        self.count += 1
        if self.value is None:
            self.value = float(x)
        else:
            self.value = x * self.k + self.value * (1.0 - self.k)
        return self.value

    @property
    def ready(self):
        return self.count >= self.period


class Rider:
    """The strategy's memory: bar history plus the open position's story."""

    def __init__(self):
        self.ema = Ema(EMA_SLOW)
        self.closes = []            # raw integer closes, one per bar seen
        self.in_pos = False
        self.kind = ""              # "wash" or "brk" for the open position
        self.pending_kind = ""      # the leg whose buy was sent last
        self.tranches = 0
        self.entry_bar = -1         # index into closes when the fill landed
        self.peak = 0               # highest close since the fill
        self.last_ref = 0           # decision close of the latest tranche
        self.cooldown = 0

    # -- helpers ------------------------------------------------------------
    def _buy(self, state, frac):
        amount = int(frac * state.equity)
        room = state.weight_room(SYMBOL)
        amount = min(amount, state.cash, room)
        if amount < MIN_NOTIONAL:
            return []
        return [{
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        }]

    def _sell_all(self, qty):
        return [{
            "side": "sell",
            "symbol": SYMBOL,
            "qty": qty,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        }]

    # -- the per-batch decision ----------------------------------------------
    def on_batch(self, state, batch):
        bar = None
        for b in batch["bars"]:
            if b["symbol"] == SYMBOL:
                bar = b
        if bar is None:
            return []               # a minute with no bar for our symbol
        close = int(bar["c"])
        self.closes.append(close)
        mean = self.ema.push(close)
        idx = len(self.closes) - 1

        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding else 0

        if qty > 0 and not self.in_pos:
            # A fill landed at this bar's open: adopt the position and
            # remember which leg opened it and where it decided to buy.
            self.in_pos = True
            self.kind = self.pending_kind or "wash"
            self.tranches = 1
            self.entry_bar = idx
            self.peak = close
            self.last_ref = self.closes[-2] if len(self.closes) >= 2 else close
        if qty <= 0 and self.in_pos:
            self.in_pos = False
            self.kind = ""
            self.tranches = 0
            self.cooldown = COOLDOWN_BARS

        if state.warming_up:
            return []               # warm-up bars build history; orders refuse

        if self.in_pos:
            return self._manage(state, holding, close, idx)
        return self._seek(state, close, mean, idx)

    def _manage(self, state, holding, close, idx):
        if holding is None or holding.qty <= 0 or holding.cost <= 0:
            return []               # nothing to manage; never divide by zero
        if close > self.peak:
            self.peak = close
        value = state.value(SYMBOL, holding.qty)
        pnl_bps = (value - holding.cost) * 10000.0 / holding.cost
        held = idx - self.entry_bar
        trail = (self.peak - close) * 10000.0 / self.peak

        if self.kind == "wash":
            if pnl_bps >= WASH_TP_BPS or pnl_bps <= -WASH_SL_BPS:
                return self._sell_all(holding.qty)
            if pnl_bps >= WASH_ARM_BPS and trail >= WASH_TRAIL_BPS:
                return self._sell_all(holding.qty)
            if held >= WASH_MAX_HOLD:
                return self._sell_all(holding.qty)
            if self.tranches < WASH_MAX_TRANCHES:
                step = self.last_ref * (1.0 - WASH_STEP_BPS / 10000.0)
                if close <= step:
                    orders = self._buy(state, WASH_FRAC)
                    if orders:
                        self.tranches += 1
                        self.last_ref = close
                        return orders
            return []

        # Breakout leg: a wide trailing stop, a hard stop, a maximum hold.
        if pnl_bps <= -BRK_SL_BPS or trail >= BRK_TRAIL_BPS:
            return self._sell_all(holding.qty)
        if held >= BRK_MAX_HOLD:
            return self._sell_all(holding.qty)
        return []

    def _seek(self, state, close, mean, idx):
        if self.cooldown > 0:
            self.cooldown -= 1
            return []
        if not self.ema.ready:
            return []
        scored = state.seq - state.warmup_bars
        bars_left = WINDOW_BARS - scored

        # Leg one: washout.
        if bars_left > WASH_NO_ENTRY_LAST and len(self.closes) >= WASH_HIGH_WINDOW:
            high = max(self.closes[-WASH_HIGH_WINDOW:])
            dd_bps = (high - close) * 10000.0 / high
            stretch = (close / mean - 1.0) * 10000.0
            pausing = close >= self.closes[-2] * (1.0 - WASH_STAB_BPS / 10000.0)
            if dd_bps >= WASH_DD_BPS and stretch <= -WASH_STRETCH_BPS and pausing:
                orders = self._buy(state, WASH_FRAC)
                if orders:
                    self.pending_kind = "wash"
                    return orders

        # Leg two: breakout.
        if bars_left > BRK_NO_ENTRY_LAST and len(self.closes) > BRK_WINDOW:
            high = max(self.closes[-BRK_WINDOW - 1:-1])
            pulse = (close / self.closes[-BRK_PULSE_WINDOW - 1] - 1.0) * 10000.0
            if close >= high and pulse >= BRK_PULSE_BPS and close > mean:
                orders = self._buy(state, BRK_FRAC)
                if orders:
                    self.pending_kind = "brk"
                    return orders
        return []


RIDER = Rider()


def on_batch(state, batch):
    return RIDER.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
