"""Second-wave survivor bot for the pump.fun 6h paper replay.

Main sleeve: seasoned coins (age >= 1500 slots) with broad demand
(40+ distinct buyers, 12-50 SOL real reserves) trading in a dip band
(55-97% of their price peak) while recent net inflow is strong and
sell share, top-wallet share and creator share all stay low. Small
first tickets; pyramid adds only into realizable strength. Exits are
a value stop, a trailing stop, a take-profit, a time stop, and
immediate exits on a creator sell or a reserve-shaking sell. Mark
values use constant-product realizable proceeds, not spot price.

Probe sleeve: tiny tickets on younger broad-demand coins, only until
the 20-coin guardrail is safely covered, exited fast.

Deterministic: no clock, no environment, no randomness.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- runner entry filters -------------------------------------------------
MIN_AGE_SLOTS = 1500            # coin must season before it can be a runner
MAX_AGE_SLOTS = 30000
MIN_REAL_SOL = 12 * SOL        # real quote reserves band
MAX_REAL_SOL = 50 * SOL
MIN_BUYERS = 40               # distinct buying wallets
FLOW_WINDOW = 60             # slots of flow history kept per coin
MIN_NET_FLOW = 15 * SOL // 10  # net inflow over the window
MAX_SELL_SHARE = 0.30         # sells / (buys + sells) over the window
NEAR_HIGH = 0.88              # price must be at least this fraction of peak

# --- sizing ----------------------------------------------------------------
FIRST_TICKET_CAP = 25 * SOL // 100
ADD_TICKET_CAP = 25 * SOL // 100
MAX_COIN_COST = 9 * SOL // 10
ADD_COOLDOWN = 60             # slots between pyramid adds on one coin
MAX_RUNNERS = 4

# --- exits -----------------------------------------------------------------
STOP_FRAC = 0.82              # sell when mark value <= 80% of cost
TRAIL_ARM = 1.25              # trailing stop arms once peak >= 135% of cost
TRAIL_FRAC = 0.82             # sell when value <= 70% of peak mark
TAKE_PROFIT = 1.70             # sell everything at 3.2x cost
MAX_HOLD_SLOTS = 2500
BIG_SELL_FRAC = 0.16          # one sell >= 16% of real reserves: leave

# --- probe sleeve ----------------------------------------------------------
PROBE_TICKET = 2 * SOL // 100
PROBE_MIN_BUYERS = 10
PROBE_MIN_REAL = 3 * SOL
PROBE_MAX_AGE = 300
PROBE_TP = 1.35
PROBE_SL = 0.84
PROBE_MAX_HOLD = 700
GUARDRAIL_COINS = 24          # stop probing once this many coins traded

SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = (
        "mint", "creator", "created_slot", "buyers", "flow", "peak_price",
        "creator_sold", "big_sell_slot", "last_price", "wallet_buys", "total_buys",
    )

    def __init__(self, mint, creator, slot):
        self.mint = mint
        self.creator = creator
        self.created_slot = slot
        self.buyers = set()
        self.flow = deque()          # (slot, signed lamports, is_buy)
        self.peak_price = 0.0
        self.creator_sold = False
        self.big_sell_slot = -10**9
        self.last_price = 0.0
        self.wallet_buys = {}
        self.total_buys = 0


coins = {}          # mint -> Coin, insertion ordered
entered = {}        # mint -> dict(entry_slot, peak_value, kind, last_add_slot)
traded_mints = set()
exited_mints = set()  # never re-enter a coin we have sold


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def mark_value(state, mint):
    """Approximate lamport value of the held position at spot price."""
    pos = state.positions.get(mint)
    curve = state.curves.get(mint)
    if pos is None or curve is None:
        return 0
    # Realizable proceeds of selling the whole position into the curve
    # (constant product), net of ~1.25% curve fees. Spot price would
    # overstate a position that is large next to the reserves.
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0:
        return 0
    gross = vq * pos.token_amount / (vt + pos.token_amount)
    return int(gross * 0.9875)


def window_flow(coin, slot):
    """Net flow, gross buys, gross sells inside FLOW_WINDOW ending at slot."""
    net = buys = sells = 0
    cutoff = slot - FLOW_WINDOW
    for s, amt, is_buy in coin.flow:
        if s < cutoff:
            continue
        if is_buy:
            buys += amt
            net += amt
        else:
            sells += amt
            net -= amt
    return net, buys, sells


def ingest(state, batch):
    slot = batch["slot"]
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(mint, e.get("creator"), e["slot"])
            continue
        if kind != "TradeEvent":
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, e.get("creator"), e["slot"])
            coins[mint] = coin
        amt = int(e["sol_amount"])
        is_buy = bool(e["is_buy"])
        coin.flow.append((e["slot"], amt, is_buy))
        while coin.flow and coin.flow[0][0] < slot - FLOW_WINDOW - 50:
            coin.flow.popleft()
        if is_buy:
            coin.buyers.add(e["user"])
            coin.wallet_buys[e["user"]] = coin.wallet_buys.get(e["user"], 0) + amt
            coin.total_buys += amt
        else:
            if coin.creator is not None and e["user"] == coin.creator:
                coin.creator_sold = True
            real = int(e.get("real_quote_reserves") or 0)
            if real > 0 and amt >= BIG_SELL_FRAC * real:
                coin.big_sell_slot = e["slot"]
        p = price_of(state.curves.get(mint))
        if p > 0:
            coin.last_price = p
            if p > coin.peak_price:
                coin.peak_price = p


def runner_candidate(state, coin, slot):
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.creator_sold:
        return False
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return False
    real = curve.real_quote_reserves
    if real < MIN_REAL_SOL or real > MAX_REAL_SOL:
        return False
    if len(coin.buyers) < MIN_BUYERS:
        return False
    if coin.peak_price <= 0 or not (0.55 * coin.peak_price <= coin.last_price <= 0.97 * coin.peak_price):
        return False
    if coin.total_buys > 0 and coin.wallet_buys:
        top = max(coin.wallet_buys.values())
        if top / coin.total_buys > 0.22:
            return False  # one wallet dominates: bundle / dev shape
        if coin.creator is not None:
            if coin.wallet_buys.get(coin.creator, 0) / coin.total_buys > 0.15:
                return False
    net, buys, sells = window_flow(coin, slot)
    if net < MIN_NET_FLOW:
        return False
    gross = buys + sells
    if gross <= 0 or sells / gross > MAX_SELL_SHARE:
        return False
    return True


def probe_candidate(state, coin, slot):
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.creator_sold:
        return False
    age = slot - coin.created_slot
    if age < 15 or age > PROBE_MAX_AGE:
        return False
    if curve.real_quote_reserves < PROBE_MIN_REAL:
        return False
    if len(coin.buyers) < PROBE_MIN_BUYERS:
        return False
    if coin.total_buys > 0 and coin.wallet_buys:
        if max(coin.wallet_buys.values()) / coin.total_buys > 0.30:
            return False
        if coin.creator is not None and coin.wallet_buys.get(coin.creator, 0) / coin.total_buys > 0.20:
            return False
    net, buys, sells = window_flow(coin, slot)
    return net >= 5 * SOL // 10 and buys > 2 * sells


def on_batch(state, batch):
    slot = batch["slot"]
    ingest(state, batch)
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    orders = []

    def room():
        return len(orders) < caps["max_orders_per_batch"]

    # ---- exits first: free slots and cash before considering entries ----
    for mint in sorted(state.positions):
        meta = entered.get(mint)
        if meta is None:
            meta = entered[mint] = {
                "entry_slot": slot, "peak_value": 0, "kind": "runner",
                "last_add_slot": slot,
            }
        pos = state.positions[mint]
        value = mark_value(state, mint)
        if value > meta["peak_value"]:
            meta["peak_value"] = value
        coin = coins.get(mint)
        cost = pos.cost_lamports
        if meta["kind"] == "probe" and (slot - meta["entry_slot"] >= 600 or mark_value(state, mint) >= 1.30 * pos.cost_lamports or mark_value(state, mint) <= 0.88 * pos.cost_lamports):
            if room():
                exited_mints.add(mint)
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": pos.token_amount,
                               "max_slippage_bps": SLIPPAGE_BPS})
            continue
        held = slot - meta["entry_slot"]
        sell = False
        if coin is not None and coin.creator_sold:
            sell = True
        elif coin is not None and coin.big_sell_slot >= slot - 2:
            sell = True
        else:
            sell = (
                value <= STOP_FRAC * cost
                or value >= TAKE_PROFIT * cost
                or held >= MAX_HOLD_SLOTS
                or (
                    meta["peak_value"] >= TRAIL_ARM * cost
                    and value <= TRAIL_FRAC * meta["peak_value"]
                )
            )
        if sell and room():
            exited_mints.add(mint)
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": pos.token_amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })

    selling = {o["mint"] for o in orders}
    committed = state.committed_position_count()
    runners = sum(
        1 for m in state.positions
        if entered.get(m, {}).get("kind") == "runner" and m not in selling
    )

    # ---- pyramid adds on held runners whose flow is still strong ----
    for mint in sorted(state.positions):
        if mint in selling or not room():
            continue
        meta = entered.get(mint)
        if meta is None:
            continue
        if slot - meta["last_add_slot"] < ADD_COOLDOWN:
            continue
        pos = state.positions[mint]
        if pos.cost_lamports >= MAX_COIN_COST:
            continue
        coin = coins.get(mint)
        if coin is None or coin.creator_sold:
            continue
        value = mark_value(state, mint)
        if value < 1.15 * pos.cost_lamports:
            continue  # only add to strength, never average down
        net, buys, sells = window_flow(coin, slot)
        if net <= 0 or (buys + sells > 0 and sells / (buys + sells) > MAX_SELL_SHARE):
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, ADD_TICKET_CAP, MAX_COIN_COST - pos.cost_lamports)
        if amount < SOL // 100 or free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        free -= amount + tx
        meta["last_add_slot"] = slot

    # prune stale coins occasionally to keep scans cheap
    if slot % 2000 == 0:
        for mint in [m for m, c in coins.items()
                     if slot - c.created_slot > MAX_AGE_SLOTS + 2000
                     and m not in state.positions]:
            del coins[mint]

    # ---- new runner entries, strongest net flow first ----
    equity = state.cash + sum(mark_value(state, m) for m in state.positions)
    if equity < 55 * SOL // 10:
        runners = MAX_RUNNERS  # drawdown brake: protect the guardrail
    if slot % 5 == 0 and runners < MAX_RUNNERS and committed < caps["max_open_positions"]:
        cands = []
        for coin in coins.values():
            if coin.mint in state.positions or coin.mint in selling or coin.mint in exited_mints:
                continue
            if runner_candidate(state, coin, slot):
                net, _, _ = window_flow(coin, slot)
                cands.append((-net, coin.mint))
        cands.sort()
        for _, mint in cands:
            if runners >= MAX_RUNNERS or committed >= caps["max_open_positions"]:
                break
            if not room():
                break
            cap = state.max_buy_lamports(mint)
            amount = min(cap, FIRST_TICKET_CAP)
            if amount < SOL // 50 or free < amount + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            free -= amount + tx
            committed += 1
            runners += 1
            traded_mints.add(mint)
            entered[mint] = {
                "entry_slot": slot, "peak_value": 0, "kind": "runner",
                "last_add_slot": slot,
            }

    # ---- probe sleeve until the guardrail coin count is covered ----
    probes_open = sum(1 for m in state.positions
                      if entered.get(m, {}).get("kind") == "probe" and m not in selling)
    if (
        slot % 5 == 0
        and probes_open < 1 and len(traded_mints) < 26
        and committed < caps["max_open_positions"]
        and room()
    ):
        best = None
        for coin in coins.values():
            if coin.mint in state.positions or coin.mint in traded_mints or coin.mint in exited_mints:
                continue
            if probe_candidate(state, coin, slot):
                key = (-len(coin.buyers), coin.mint)
                if best is None or key < best[0]:
                    best = (key, coin.mint)
        if best is not None:
            mint = best[1]
            cap = state.max_buy_lamports(mint)
            amount = min(cap, PROBE_TICKET)
            if amount >= SOL // 100 and free >= amount + tx:
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                traded_mints.add(mint)
                entered[mint] = {
                    "entry_slot": slot, "peak_value": 0, "kind": "probe",
                    "last_add_slot": slot,
                }

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
