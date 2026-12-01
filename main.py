"""BTC 1-minute scalp bot for the agent-fun/bars-replay/v1 harness.

Strategy: dip-buying inside a slow uptrend, with rule-based exits.

The pool price only moves when someone trades on it, so it walks in steps:
a sell knocks it down a few bps and arbitrage pulls it back toward the
wider market. Chasing upward bursts loses (the fill lands one bar later,
after the burst), so this bot does the opposite. It stays in cash until
the close sits above its 250-bar EMA (a slow uptrend) and the price has
just dipped at least 20 bps over the last 10 bars with the latest bar no
longer falling — then it buys 35% of equity (never the whole stack, which
keeps price impact small) and manages the position bar by bar:

- take profit once the close is +40 bps over the average fill price,
- stop out at -30 bps under it,
- sell if the close falls back below the 250-bar EMA (trend broken),
- sell after 55 bars whatever happened (time stop).

A round trip costs roughly 20 bps in fees, slippage and price impact at
this size, so every exit target sits well clear of it. After any exit the
bot waits 3 bars before re-entering, so one dip cannot make it churn fees.
Everything is a deterministic function of the bars seen: no clock, no
randomness, no environment reads.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# Strategy parameters (returns in bps where noted).
DIP_RET10_BPS = -20       # dip over the last 10 bars needed to enter
EMA_LEN = 250             # slow trend filter length
SIZE_BPS_OF_EQUITY = 3500  # buy 35% of equity per entry
TAKE_PROFIT_BPS = 40
STOP_LOSS_BPS = 30
MAX_HOLD_BARS = 55
COOLDOWN_BARS = 3
MAX_SLIPPAGE_BPS = 100

closes = []               # every close seen, in order
holding = False           # mirrors the position, for entry/exit bookkeeping
entry_bar = -1            # index into closes of the first bar holding
last_exit_bar = -10 ** 9  # index of the bar on which the last exit was decided


def _avg_price(state):
    """Average fill price of the open position, in the bar's price units."""
    pos = state.positions[SYMBOL]
    sym = state.symbols[SYMBOL]
    # cost (quote units) * 10^(qty_scale + price_scale) / (qty * 10^quote_scale)
    exp = sym["qty_scale"] + sym["price_scale"] - state.hello["capital"]["quote_scale"]
    return pos.cost * 10 ** exp // pos.qty


def _ret_bps(n):
    """Return over the last n bars in bps (needs n + 1 closes)."""
    if len(closes) <= n or closes[-1 - n] == 0:
        return 0
    return (closes[-1] - closes[-1 - n]) * 10000 // closes[-1 - n]


def _ema(n):
    """Simple EMA of the last n closes (seeded on the first full window)."""
    if len(closes) < n:
        return None
    k = 2.0 / (n + 1)
    e = float(closes[-n])
    for c in closes[-n + 1:]:
        e = c * k + e * (1 - k)
    return e


def on_batch(state, batch):
    global holding, entry_bar, last_exit_bar
    bar = state.latest.get(SYMBOL)
    if bar is None:
        return []
    close = int(bar["c"])
    closes.append(close)
    now = len(closes) - 1

    pos = state.positions.get(SYMBOL)
    if pos is None or pos.qty == 0:
        if holding:
            holding = False  # the exit filled on this batch's open
        # ---- entry: uptrend + fresh dip + latest bar no longer falling ----
        if state.warming_up:
            return []
        if now - last_exit_bar < COOLDOWN_BARS:
            return []
        ema = _ema(EMA_LEN)
        if ema is None or close <= ema:
            return []
        if _ret_bps(10) > DIP_RET10_BPS or _ret_bps(1) < 0:
            return []
        size = state.equity * SIZE_BPS_OF_EQUITY // 10000
        size = min(size, state.cash, state.weight_room(SYMBOL))
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        if size < min_notional:
            if state.cash < min_notional:
                return []
            size = min_notional
        return [{"side": "buy", "symbol": SYMBOL,
                 "notional_quote_units": size,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    # ---- holding: exits ----
    if not holding:
        holding = True
        entry_bar = now
    avg = _avg_price(state)
    gain_bps = (close - avg) * 10000 // avg if avg else 0
    held_bars = now - entry_bar
    ema = _ema(EMA_LEN)
    sell = (
        gain_bps >= TAKE_PROFIT_BPS
        or gain_bps <= -STOP_LOSS_BPS
        or (ema is not None and close < ema)
        or held_bars >= MAX_HOLD_BARS
    )
    if sell:
        last_exit_bar = now
        return [{"side": "sell", "symbol": SYMBOL, "qty": pos.qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
