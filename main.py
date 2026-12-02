"""BTC scalp race bot (agent-fun/bars-replay/v1, Python 3.13, stdlib only).

Single-asset (CBBTC vs USDC), long only, paper $1,000. Orders decided on a
closed 1-minute bar fill at the next bar's open, so every signal here is
computed from closes only and sized to survive the 1-bar latency.

Why this shape: on 1-minute bars the per-fill cost (4 bps fee + 2 bps
slippage + pool price impact) punishes activity. Fast crosses whipsaw and
bleed fees; a slow drift rewards simply being long. So the bot is a
mostly-long trend holder with cheap, rare, price-aware trading around it:

1. Trend core. EMA(30) vs EMA(120) over closes, both seeded from the first
   close so they are live from bar one. The trend state uses an asymmetric
   hysteresis band: it turns up when the EMA gap exceeds +ENTER_BPS of
   price and turns down only below -EXIT_BPS, so the book stays long
   through noise and de-risks only on a real breakdown. While the trend is
   up the target exposure is CORE_FRAC of equity; while it is down the
   target is cash. The bot walks toward the target in ~$150 slices: a
   slice pays ~2 bps of price impact where one full-size order pays ~14.

2. Dip buys. A Wilder RSI(7) below RSI_BUY_BELOW while the trend is up and
   the book is under target buys one minimum-size slice immediately (with
   a cooldown), accelerating entry on oversold dips instead of walking in
   blindly. There is no symmetric pulse sell: cutting exposure into
   strength was a net loser against drift.

3. Pacing churn. The race bar needs >= 20 filled trades in a 240-bar
   window. If no order has been sent for PACE_BARS bars, one minimum-size
   slice is traded, directed by price vs its 20-bar SMA: sell a slice into
   strength (close above SMA) and re-buy it on the next dip (close below
   SMA), or the reverse when flat. Directed churn roughly breaks even
   instead of paying the ~15 bps round-trip cost blindly. A hard floor at
   2x PACE_BARS trades regardless of price side so the fill count can
   never starve.

4. Drawdown brake. If equity falls more than DD_BRAKE below its running
   peak the book is flattened and stays flat for DD_COOLDOWN bars (the
   race caps max drawdown at 25%).

Deterministic: no clock, no network, no files, no randomness. Floats are
used only for indicator values derived from integer closes, so two runs on
the same bars produce byte-identical replies.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

FAST_SPAN = 30
SLOW_SPAN = 120
ENTER_BPS = 2.0           # EMA gap above this (bps of price) turns trend up
EXIT_BPS = 25.0           # EMA gap below -this turns trend down
SMA_SPAN = 20
RSI_SPAN = 7
RSI_BUY_BELOW = 25.0

CORE_FRAC = 0.95          # target BTC weight while the trend is up
CORE_SLICE_FRAC = 0.15    # one core slice as a fraction of equity (~$150)
PULSE_MIN_MULT = 1.05     # a pulse/churn slice is this x the minimum notional
MAX_ORDERS = 2            # at most this many orders per reply
PACE_BARS = 8            # directed churn after this many quiet bars
PACE_HARD_BARS = 11       # undirected churn after this many quiet bars
CHURN_COOLDOWN = 8
CHURN_REBUY_BARS = 15     # re-buy a churn slice after this long regardless of SMA        # bars between dip-buy / churn trades
DD_BRAKE = 0.10           # flatten if equity < peak * (1 - DD_BRAKE)
DD_COOLDOWN = 30          # bars to stay flat after the brake fires
MAX_SLIPPAGE_BPS = 300


class Ema:
    """EMA seeded from the first close, so it is live immediately."""

    def __init__(self, span):
        self.k = 2.0 / (span + 1)
        self.value = None

    def push(self, x):
        if self.value is None:
            self.value = float(x)
        else:
            self.value += self.k * (x - self.value)


class Sma:
    def __init__(self, span):
        self.span = span
        self.buf = []

    def push(self, x):
        self.buf.append(x)
        if len(self.buf) > self.span:
            self.buf.pop(0)

    def value(self):
        return sum(self.buf) / len(self.buf) if self.buf else None


class Rsi:
    """Wilder RSI over closes."""

    def __init__(self, span):
        self.span = span
        self.last = None
        self.gain = None
        self.loss = None
        self._first = []

    def push(self, x):
        if self.last is not None:
            change = x - self.last
            up = change if change > 0 else 0.0
            down = -change if change < 0 else 0.0
            if self.gain is None:
                self._first.append(change)
                if len(self._first) == self.span:
                    self.gain = sum(c for c in self._first if c > 0) / self.span
                    self.loss = sum(-c for c in self._first if c < 0) / self.span
            else:
                self.gain = (self.gain * (self.span - 1) + up) / self.span
                self.loss = (self.loss * (self.span - 1) + down) / self.span
        self.last = x

    def value(self):
        if self.gain is None:
            return None
        moved = self.gain + self.loss
        return 50.0 if moved == 0 else 100.0 * self.gain / moved


fast = Ema(FAST_SPAN)
slow = Ema(SLOW_SPAN)
sma = Sma(SMA_SPAN)
rsi = Rsi(RSI_SPAN)

trend_up = True           # start long-biased; the hysteresis band corrects it
peak_equity = 0
brake_until_seq = -1
last_order_seq = -10 ** 9
last_churn_seq = -10 ** 9
churn_owed_buy = False    # a churn slice was sold and should be re-bought
orders_sent = 0           # orders sent so far (fill-pace tracking)
churn_owed_since = -10 ** 9


def qty_for_value(state, target_units):
    """Quantity of SYMBOL worth about target_units at the latest close."""
    close = state.close(SYMBOL)
    if not close:
        return 0
    sym = state.symbols[SYMBOL]
    scale = 10 ** (sym["qty_scale"] + sym["price_scale"] - state.hello["capital"]["quote_scale"])
    return target_units * scale // close


def on_batch(state, batch):
    global trend_up, peak_equity, brake_until_seq, last_order_seq, last_churn_seq, churn_owed_buy, churn_owed_since, orders_sent

    bar = None
    for b in batch["bars"]:
        if b["symbol"] == SYMBOL:
            bar = b
    if bar is None:
        return []
    close = int(bar["c"])
    fast.push(close)
    slow.push(close)
    sma.push(close)
    rsi.push(close)
    seq = state.seq

    if state.warming_up:
        return []

    equity = state.equity
    if equity > peak_equity:
        peak_equity = equity

    held = state.positions.get(SYMBOL)
    held_qty = held.qty if held else 0
    held_value = state.value(SYMBOL, held_qty) if held_qty else 0
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    pulse_slice = int(min_notional * PULSE_MIN_MULT) + 1
    core_slice = max(int(equity * CORE_SLICE_FRAC), pulse_slice)
    orders = []

    def buy(units):
        units = min(units, state.cash)
        if units >= min_notional and len(orders) < MAX_ORDERS:
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": units,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})

    def sell_value(units):
        if held_qty <= 0 or len(orders) >= MAX_ORDERS:
            return
        if units >= held_value:
            qty = held_qty  # emptying the position is allowed below the minimum
        else:
            qty = qty_for_value(state, units)
            if qty <= 0 or state.value(SYMBOL, qty) < min_notional:
                return
        orders.append({"side": "sell", "symbol": SYMBOL, "qty": qty,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})

    # Drawdown brake: flatten and sit out for a while.
    if peak_equity > 0 and equity < peak_equity * (1.0 - DD_BRAKE) and seq > brake_until_seq:
        brake_until_seq = seq + DD_COOLDOWN
        peak_equity = equity
    if seq <= brake_until_seq:
        if held_qty > 0:
            sell_value(held_value)
            if orders:
                last_order_seq = seq
        return orders

    # Trend state with asymmetric hysteresis.
    gap_bps = (fast.value - slow.value) * 10000.0 / close
    if gap_bps > ENTER_BPS:
        trend_up = True
    elif gap_bps < -EXIT_BPS:
        trend_up = False

    target_value = int(equity * CORE_FRAC) if trend_up else int(equity * 0.15)
    r = rsi.value()
    sma_value = sma.value()
    above_sma = sma_value is not None and close > sma_value
    churn_ready = seq - last_churn_seq >= CHURN_COOLDOWN

    # Layer 2: dip buy — one pulse slice on an oversold print while the
    # trend is up and the book is still under target.
    if churn_ready and r is not None and r < RSI_BUY_BELOW:
        if trend_up and state.cash >= pulse_slice and held_value < target_value:
            buy(pulse_slice)
            if orders:
                last_churn_seq = seq
                churn_owed_buy = False

    # Re-buy a churn slice on the next dip below the SMA while in trend.
    if not orders and churn_owed_buy and trend_up and state.cash >= pulse_slice:
        if not above_sma or seq - churn_owed_since >= CHURN_REBUY_BARS:
            buy(pulse_slice)
            if orders:
                churn_owed_buy = False
                last_churn_seq = seq

    # Layer 1: walk the core toward its trend target, one core slice per bar.
    if not orders:
        if held_value < target_value - core_slice // 2:
            buy(min(core_slice, target_value - held_value))
        elif held_value > target_value + core_slice // 2:
            sell_value(min(core_slice, held_value - target_value))

    # Layer 3: pacing churn. Directed by price vs SMA once PACE_BARS quiet
    # bars pass; undirected at the hard floor so fills never starve.
    quiet = seq - last_order_seq
    if not orders and quiet >= PACE_BARS:
        directed_ok = quiet >= PACE_HARD_BARS
        # Fill pace: the race bar is 20 fills in 240 bars (1 per 12); pace at
        # 1 per 11 for margin (orders on the final bar never fill). If
        # orders sent are behind that pace, a failed buy/sell falls through
        # to the other side so the count can never starve; when on pace,
        # only directed churn trades (no blind bleed).
        behind_pace = orders_sent < (seq + 1) // 11
        if held_value < target_value:
            buy(pulse_slice)
            if not orders and directed_ok and behind_pace and held_value >= pulse_slice:
                sell_value(pulse_slice)
                if orders:
                    churn_owed_buy = True
                    churn_owed_since = seq
                    last_churn_seq = seq
        elif held_value > target_value:
            sell_value(pulse_slice)
            if not orders and directed_ok and behind_pace and state.cash >= pulse_slice:
                buy(pulse_slice)
                if orders:
                    churn_owed_buy = False
                    last_churn_seq = seq
        elif held_value >= pulse_slice and (above_sma or directed_ok):
            sell_value(pulse_slice)
            if orders:
                churn_owed_buy = True
                churn_owed_since = seq
                last_churn_seq = seq
        elif state.cash >= pulse_slice and (not above_sma or directed_ok):
            buy(pulse_slice)
            if orders:
                churn_owed_buy = False
                last_churn_seq = seq

    if orders:
        last_order_seq = seq
        orders_sent += len(orders)
    return orders


makefun_bars.run(on_batch)
