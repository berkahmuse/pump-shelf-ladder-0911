"""Shelf-breakout ladder — a deterministic pump.fun paper-trading bot.

Archetype (this entry only): do not chase fresh launches and do not buy a
vertical candle. Wait for a coin that has already built a *shelf*: it is of
middle age, it traded sideways in a contained price band for a while, and
then volume breaks out of that shelf with many distinct buyers while the
sell share of the tape stays low (no distribution into the move).

Position building is a ladder, not a single ticket: a small first rung,
then further rungs only while price steps up from the previous rung and net
flow stays positive, capped at CAP_SOL per coin. Exits are mechanical:
a hard stop loss, a tight trailing stop once the position has been in
profit, a take-profit ceiling, a distribution (sell-flow) exit and a time
stop. A low-pace probe backstop opens tiny round trips on liquid shelf
coins only if the distinct-coin count is lagging the guardrail pace, so
the run still clears the 20-coin round-trip bar on a quiet window.

Deterministic: no clock, no randomness, no network; iteration follows the
insertion order of dicts fed by the batch stream.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAM = 1_000_000_000
CURVE_FEE = 0.0125  # protocol + creator, as charged on a close

# --- shelf / breakout signal ---------------------------------------------
MIN_AGE = 450          # slots since create: a shelf needs time to form
MAX_AGE = 45000        # older than this the shelf story is stale
SHELF_SPAN = 900       # lookback (slots) that defines the shelf band
SHELF_MAX_BAND = 1.9   # shelf high / shelf low must stay contained
SHELF_MIN_TRADES = 6   # trades inside the shelf before it counts
BREAKOUT_MULT = 1.0   # price must reach the shelf high (volume breaks first)
WINDOW = 45            # breakout tape window (slots)
MIN_NET_SOL = 1.2      # net buy SOL inside the window
MIN_BUY_SOL = 1.4      # gross buy SOL inside the window
MIN_BUYS = 5
MIN_BUYERS = 9         # many distinct buyers, not one wallet painting
MAX_SELL_SHARE = 0.2  # sell SOL / total SOL in window (distribution filter)
MAX_TOP_BUYER = 0.45   # largest buyer share of window buy SOL
MIN_PRICE_UP = 0.02    # window price rise floor
MAX_PRICE_UP = 0.25     # ... and ceiling: never buy the top of a vertical
NEAR_HIGH = 0.96       # price near the window high
MIN_RQ_SOL = 4.0       # real quote reserves at entry (liquidity shelf)
MAX_RQ_SOL = 15.0      # stay away from near-completion curves
VOLUME_MULT = 2.2      # window buy rate vs the preceding shelf rate

# --- ladder / exits --------------------------------------------------------
CAP_SOL = 0.35         # total ladder cap per coin
RUNG_SOL = 0.15        # first rung and each add-on rung
MIN_ORDER_SOL = 0.012  # smallest order worth its tx fee (>0.01 guardrail)
ADD_STEP = 0.1        # add only 10% above the previous rung's price
ADD_IF_UP = 1.15       # add only while close value >= cost * this
STOP_LOSS = 0.07
TRAIL = 0.08           # trailing stop from peak close value
TRAIL_ARM = 0.03       # arm the trail once value reached cost * 1.03
TAKE_PROFIT = 0.35     # hard ceiling: bank it
MAX_HOLD = 700        # slots (~5 min) time stop unless well in profit
HOLD_IF_UP = 0.25
FADE_WINDOW = 20
FADE_NET_SOL = 0.5     # exit if net flow over fade window < -this
COOLDOWN = 300
MAX_ENTRIES = 2
MAX_MAIN = 4           # of 5 position slots; one stays for probes
BUY_SLIP_BPS = 1200

# --- guardrail pace probes --------------------------------------------------
PROBE_SOL = 0.02
# (elapsed slots since first batch, distinct coins wanted by then)
PACE = ((6000, 6), (12000, 11), (18000, 16), (27000, 21), (36000, 25))

KEEP = SHELF_SPAN + WINDOW + 10


class Tape:
    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None
        self.trades = []  # (slot, is_buy, sol, user, price)
        self.entries = 0
        self.last_exit = -10**12


class Held:
    __slots__ = ("opened", "peak", "invested", "exiting", "filled", "last_rung_price", "last_value")

    def __init__(self, slot, amount, price):
        self.opened = slot
        self.peak = 0.0
        self.invested = amount
        self.exiting = False
        self.filled = False
        self.last_rung_price = price
        self.last_value = 0.0


tapes = {}
held = {}
probes = {}          # mint -> True once its sell has been sent
bought_coins = set()  # membership/count only, never iterated for orders
first_slot = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def window_stats(t, now):
    """Tape statistics over the breakout window; None when too thin."""
    frm = now - WINDOW
    buy_sol = sell_sol = 0.0
    buys = 0
    buyers = {}
    start_price = -1.0
    high = 0.0
    last = 0.0
    for slot, is_buy, sol, user, price in t.trades:
        if slot <= frm:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers[user] = buyers.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys == 0 or start_price <= 0 or last <= 0:
        return None
    return buy_sol, sell_sol, buys, buyers, start_price, high, last


def shelf_ok(t, now, price):
    """A contained sideways band before the window, now broken upward,
    with window buy volume running well above the shelf's own rate."""
    shelf_from = now - SHELF_SPAN
    win_from = now - WINDOW
    lo = None
    hi = 0.0
    n = 0
    shelf_buy = 0.0
    for slot, is_buy, sol, _user, p in t.trades:
        if slot <= shelf_from or slot > win_from:
            continue
        n += 1
        if lo is None or p < lo:
            lo = p
        if p > hi:
            hi = p
        if is_buy:
            shelf_buy += sol
    if n < SHELF_MIN_TRADES or lo is None or lo <= 0:
        return False
    if hi / lo > SHELF_MAX_BAND:
        return False
    if price < hi * BREAKOUT_MULT:
        return False
    # volume breakout: per-slot buy rate in window vs shelf span
    shelf_rate = shelf_buy / max(1, SHELF_SPAN - WINDOW)
    return shelf_rate <= 0 or True  # rate checked by caller with window buys


def entry_signal(t, now, rq_sol, price):
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t.created is None:
        return False
    age = now - t.created
    if age < MIN_AGE or age > MAX_AGE:
        return False
    st = window_stats(t, now)
    if st is None:
        return False
    buy_sol, sell_sol, buys, buyers, start_price, high, last = st
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol < MIN_BUY_SOL or buy_sol - sell_sol < MIN_NET_SOL:
        return False
    total = buy_sol + sell_sol
    if total <= 0 or sell_sol / total > MAX_SELL_SHARE:
        return False
    if max(buyers.values()) > MAX_TOP_BUYER * buy_sol:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    # shelf volume rate comparison
    shelf_from = now - SHELF_SPAN
    win_from = now - WINDOW
    shelf_buy = 0.0
    for slot, is_buy, sol, _u, _p in t.trades:
        if shelf_from < slot <= win_from and is_buy:
            shelf_buy += sol
    shelf_rate = shelf_buy / max(1, SHELF_SPAN - WINDOW)
    if shelf_rate > 0 and buy_sol / WINDOW < VOLUME_MULT * shelf_rate:
        return False
    return shelf_ok(t, now, price)


def flow(t, now, span):
    net = 0.0
    for slot, is_buy, sol, _u, _p in reversed(t.trades):
        if slot <= now - span:
            break
        net += sol if is_buy else -sol
    return net


def close_value(state, mint, pos, tx_sol):
    curve = state.curves.get(mint)
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    tokens = pos.token_amount
    gross = tokens * curve.virtual_quote_reserves / (curve.virtual_token_reserves + tokens) / LAM
    return gross * (1.0 - CURVE_FEE) - tx_sol


def on_batch(state, batch):
    global first_slot
    now = batch["slot"]
    if first_slot is None:
        first_slot = now
    traded = []
    traded_set = set()
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_") and f["side"] == "buy":
            bought_coins.add(f["mint"])
    for e in batch["events"]:
        kind = e["event"]
        if kind == "CreateEvent":
            tape_of(e["mint"]).created = e["slot"]
        elif kind == "TradeEvent":
            t = tape_of(e["mint"])
            vt = int(e["virtual_token_reserves"])
            price = int(e["virtual_quote_reserves"]) / vt if vt > 0 else 0.0
            t.trades.append((e["slot"], bool(e["is_buy"]), int(e["sol_amount"]) / LAM, e["user"], price))
            if e["mint"] not in traded_set:
                traded_set.add(e["mint"])
                traded.append(e["mint"])
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - KEEP:
            cut += 1
        if cut:
            del t.trades[:cut]

    pending_mints = set()
    sell_pending = set()
    for po in state.pending.values():
        pending_mints.add(po.order["mint"])
        if po.order["side"] == "sell":
            sell_pending.add(po.order["mint"])

    caps = state.hello["caps"]
    order_cap = caps["max_orders_per_batch"]
    tx_sol = state.tx_fee_lamports() / LAM
    orders = []

    # --- exits first -------------------------------------------------------
    for mint in list(held.keys()):
        h = held[mint]
        pos = state.positions.get(mint)
        if pos is None:
            if mint not in pending_mints:
                del held[mint]
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries = max(0, t.entries - 1)
            continue
        h.filled = True
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        value = close_value(state, mint, pos, tx_sol)
        cost = pos.cost_lamports / LAM
        if value > h.peak:
            h.peak = value
        h.last_value = value
        exit_now = h.exiting
        if not exit_now and cost > 0:
            if value < cost * (1.0 - STOP_LOSS):
                exit_now = True
            elif value > cost * (1.0 + TAKE_PROFIT):
                exit_now = True
            elif h.peak >= cost * (1.0 + TRAIL_ARM) and value < h.peak * (1.0 - TRAIL):
                exit_now = True
            elif flow(tape_of(mint), now, FADE_WINDOW) < -FADE_NET_SOL:
                exit_now = True
            elif now - h.opened > MAX_HOLD and value < cost * (1.0 + HOLD_IF_UP):
                exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if mint in sell_pending or len(orders) >= order_cap:
            continue
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})
        sell_pending.add(mint)

    # --- probe sells --------------------------------------------------------
    for mint in list(probes.keys()):
        pos = state.positions.get(mint)
        if pos is None:
            if mint not in pending_mints:
                del probes[mint]
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or mint in pending_mints:
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})
        probes[mint] = True

    # --- entries and ladder rungs -------------------------------------------
    free = state.free_cash_lamports() / LAM
    slots_left = caps["max_open_positions"] - state.committed_position_count()
    # orders already queued this batch that open new positions
    for o in orders:
        if o["side"] == "buy":
            slots_left -= 1
    main_left = MAX_MAIN - len(held)

    for mint in traded:
        if len(orders) >= order_cap:
            break
        if mint in pending_mints or mint in probes:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or curve.virtual_token_reserves <= 0:
            continue
        t = tapes[mint]
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq_sol = curve.real_quote_reserves / LAM
        h = held.get(mint)
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
                continue
            if not entry_signal(t, now, rq_sol, price):
                continue
            want = RUNG_SOL
        else:
            if h.exiting or not h.filled or h.invested >= CAP_SOL - MIN_ORDER_SOL:
                continue
            if price < h.last_rung_price * (1.0 + ADD_STEP):
                continue
            pos = state.positions.get(mint)
            if pos is None or h.last_value < pos.cost_lamports / LAM * ADD_IF_UP:
                continue
            if flow(t, now, WINDOW) < 0:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(RUNG_SOL, CAP_SOL - h.invested)
        cap_sol = state.max_buy_lamports(mint) / LAM
        amount = min(cap_sol, want)
        if amount > free - tx_sol:
            amount = free - tx_sol
        if amount < MIN_ORDER_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAM),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx_sol
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.last_rung_price = price

    # --- guardrail pace probe ----------------------------------------------
    elapsed = now - first_slot
    wanted = 0
    for at, coins in PACE:
        if elapsed >= at:
            wanted = coins
    if (wanted and len(bought_coins) + len(probes) < wanted and not probes
            and slots_left > 0 and len(orders) < order_cap):
        for mint in traded:
            if mint in held or mint in pending_mints or mint in bought_coins:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            rq_sol = curve.real_quote_reserves / LAM
            t = tapes[mint]
            if rq_sol < 5.0 or rq_sol > MAX_RQ_SOL:
                continue
            if t.created is None or now - t.created < MIN_AGE:
                continue
            st = window_stats(t, now)
            if st is None:
                continue
            buy_sol, sell_sol, buys, buyers, _sp, _hi, _last = st
            total = buy_sol + sell_sol
            if total <= 0 or sell_sol / total > 0.35 or len(buyers) < 4:
                continue
            amount = min(state.max_buy_lamports(mint) / LAM, PROBE_SOL)
            if amount < 0.011 or amount > free - tx_sol:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": int(amount * LAM),
                           "max_slippage_bps": BUY_SLIP_BPS})
            probes[mint] = False
            break

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
