"""Pump Momentum Rider (Dec 24): confirmed-momentum paper bot for agent-fun/replay/v2.

Strategy in one paragraph: only buy bonding curves that have already proved
themselves -- real quote reserves of 25-70 SOL, at least 750 slots old, with
strong net buy flow over the last 75 slots coming from at least ten distinct
buyers, a controlled 5-30% run-up that is still near its window high, and no
creator selling into the window.  The first order is small (0.20 SOL target,
always capped at 80% of the harness size cap); up to five 0.25 SOL adds follow
only while the same flow test keeps passing, so false starts stay cheap and
runners get real size.  Exits are a -15% stop, an 18% trailing stop armed at
+12% (widened to 28% while a curve with >=55 SOL reserves is still flowing
toward completion), a flow-fade exit, a big-sell exit and time exits; there is
no fixed take-profit, because the runner has to pay for every loser and fee.
A small 0.03 SOL probe sleeve runs only when the pace toward 28 distinct
round-trip coins (the guardrail needs 20) falls behind schedule.  Total open
cost is capped at 4.5 SOL and one position at 1.25 SOL, so even a total
wipeout of everything open cannot breach the 50% drawdown guardrail; an
equity circuit breaker stops new buys long before that anyway.

Deterministic: integer lamports everywhere, explicit sorts with mint as the
tie-break, no clock, no environment, no network, no randomness.  Standard
library only; the wire protocol lives in vendor/makefun_bot.py (the kit shim).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# --- universe / entry test -------------------------------------------------
RQ_MIN = 25 * SOL
RQ_MAX = 70 * SOL
RQ_MIN_NO_AGE = 15 * SOL       # first seen via trade/mark: structure replaces age
MIN_AGE_SLOTS = 750
FLOW_WINDOW = 75
FLOW_MIN = 1_500_000_000       # 1.5 SOL net, or 5% of real reserves if larger
FLOW_RQ_BPS = 500
MIN_BUYS = 10
MIN_BUYERS = 10
MAX_BUYER_SHARE_BPS = 4_500    # largest buyer <= 45% of window buy SOL
MAX_SELL_SHARE_BPS = 3_500     # sell SOL <= 35% of buy SOL
BIG_SELL_ENTRY_FLOOR = 500_000_000
BIG_SELL_ENTRY_RQ_BPS = 400
RUNUP_MIN_BPS = 500            # +5% over the window ...
RUNUP_MAX_BPS = 3_000          # ... but not already vertical (+30%)
NEAR_HIGH_BPS = 9_200          # price >= 92% of window high
COOLDOWN_EXIT = 600
COOLDOWN_REJECT = 300
MAX_ENTRIES_PER_MINT = 2

# --- sizing ----------------------------------------------------------------
ENTRY_TARGET = 200_000_000     # 0.20 SOL
ADD_TARGET = 250_000_000       # 0.25 SOL
MAX_ADDS = 5
ADD_GAP_SLOTS = 25
ADD_MAX_DROP_BPS = 800         # no add if price fell >8% from the last fill
MIN_MAIN_ORDER = 50_000_000    # below 0.05 SOL the tx fee eats the trade
POSITION_CAP = 1_250_000_000   # 1.25 SOL cost per position
EXPOSURE_CAP = 4_500_000_000   # 4.5 SOL total open cost
MAX_MAIN_POSITIONS = 4         # 5th harness slot stays free for probes/exits
CASH_RESERVE = 50_000_000
BUY_SLIPPAGE_BPS = 1_000
SELL_SLIPPAGE_BPS = 10_000     # a failed exit costs far more than exit slippage
MAX_ORDERS_PER_REPLY = 12      # harness cap is 16; keep a margin

# --- exits -----------------------------------------------------------------
STOP_BPS = 8_500               # value <= 85% of cost: out, no exceptions
TRAIL_ARM_BPS = 11_200         # trailing arms once value >= 112% of cost
TRAIL_BPS = 8_200              # out at <= 82% of peak value (18% trail)
RIDE_TRAIL_BPS = 7_200         # 28% trail while riding toward completion
RIDE_RQ_MIN = 55 * SOL
FADE_WINDOW = 50
FADE_NET = -500_000_000
FADE_VALUE_BPS = 10_000
BIG_SELL_EXIT_FLOOR = 1 * SOL
BIG_SELL_EXIT_RQ_BPS = 600
BIG_SELL_EXEMPT_BPS = 11_500   # already +15%: let the trailing stop work
TIME_EXIT_SLOTS = 2_500
TIME_EXIT_VALUE_BPS = 10_500
HARD_HOLD_SLOTS = 6_000
CURVE_FEE_BPS = 125            # ~95 protocol + ~30 creator, charged on the way out

# --- guardrail probe sleeve -------------------------------------------------
PROBE_TARGET = 30_000_000      # 0.03 SOL: tx fee ~0.35%/side instead of ~1%
PROBE_MIN = 15_000_000
PROBE_RQ_MIN = 10 * SOL
PROBE_MAX_MOVE_BPS = 1_500     # skip coins already pumping/dumping +-15%
PROBE_EXIT_SLOTS = 120
PROBE_HARD_SLOTS = 400
PROBE_BAND_BPS = 600           # leave early on a +-6% move
ROUNDTRIP_GOAL = 28            # guardrail needs 20 distinct coins; keep margin
PACE = ((9_000, 6), (18_000, 12), (27_000, 18), (36_000, 23))

TAPE_KEEP_SLOTS = 220          # enough for the 75-slot window plus its base price


def _price(curve):
    """Marginal price scaled by 1e18, as an int (0 when reserves are unknown)."""
    if curve.virtual_token_reserves <= 0 or curve.virtual_quote_reserves <= 0:
        return 0
    return curve.virtual_quote_reserves * 10**18 // curve.virtual_token_reserves


def _liquidation(curve, tokens):
    """Conservative exit value: constant-product gross, less curve fee, capped
    at what the real reserves could actually pay."""
    if tokens <= 0 or curve.virtual_token_reserves <= 0:
        return 0
    gross = curve.virtual_quote_reserves * tokens // (curve.virtual_token_reserves + tokens)
    net = gross * (10_000 - CURVE_FEE_BPS) // 10_000
    if curve.real_quote_reserves > 0:
        net = min(net, curve.real_quote_reserves)
    return net


class Rider:
    def __init__(self):
        self.first_slot = None
        self.tape = {}          # mint -> [(slot, is_buy, sol, user, creator, price)]
        self.meta = {}          # mint -> position bookkeeping dict
        self.sent = {}          # client_id -> (kind, mint, amount)
        self.cooldown = {}      # mint -> first slot a new entry is allowed
        self.entries = {}       # mint -> main entries sent
        self.bought = set()     # mints with a filled buy >= 0.01 SOL
        self.roundtripped = set()
        self.peak_equity = 0
        self.counter = 0

    # -- bookkeeping --------------------------------------------------------
    def _cid(self, kind):
        self.counter += 1
        return "%s%d" % (kind[0], self.counter)

    def _meta(self, mint, slot, probe):
        m = self.meta.get(mint)
        if m is None:
            m = {
                "probe": probe, "entry_slot": slot, "adds": 0,
                "last_add_slot": -10**9, "last_price": 0, "peak": 0,
                "want_exit": False, "sell_chunk": 0, "abandoned": False,
            }
            self.meta[mint] = m
        return m

    def _ingest(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        touched = set()
        for e in batch["events"]:
            mint = e["mint"]
            touched.add(mint)
            if e["event"] == "TradeEvent":
                # Price from this event's own reserves: the shim has already
                # folded the whole batch into state.curves, so the curve only
                # shows the last trade's price, not each trade's.
                vt = int(e["virtual_token_reserves"])
                price = int(e["virtual_quote_reserves"]) * 10**18 // vt if vt > 0 else 0
                row = (e["slot"], bool(e["is_buy"]), int(e["sol_amount"]),
                       e["user"], e["creator"], price)
                rows = self.tape.setdefault(mint, [])
                rows.append(row)
                if len(rows) > 64:
                    cut = slot - TAPE_KEEP_SLOTS
                    self.tape[mint] = [r for r in rows if r[0] >= cut]
            elif e["event"] == "CompleteEvent":
                self.cooldown[mint] = slot + COOLDOWN_EXIT
        for mk in batch["marks"]:
            touched.add(mk["mint"])
        for f in batch["fills"]:
            self._fill(state, f, slot)
        # Positions the harness closed for us (complete/flatten) leave no meta.
        for mint in sorted(self.meta):
            if mint not in state.positions and not self._pending_mint(state, mint):
                del self.meta[mint]
        return touched

    def _fill(self, state, f, slot):
        mint = f["mint"]
        kind, _, amount = self.sent.pop(f["client_id"], (None, mint, 0))
        if f["status"] != "filled":
            if f["side"] == "buy":
                self.cooldown[mint] = slot + COOLDOWN_REJECT
                if mint not in state.positions:
                    self.meta.pop(mint, None)
            else:
                # Retry a refused exit in halves -- but a dust remainder whose
                # sale rounds to zero lamports would be refused forever, so
                # abandon that instead of spamming orders (the harness
                # flattens whatever is left at the end).
                m = self._meta(mint, slot, False)
                if f.get("reason") in ("zero_amount", "token_complete") or amount <= 1:
                    m["want_exit"] = False
                    m["abandoned"] = True
                    m["sell_chunk"] = 0
                else:
                    m["want_exit"] = True
                    m["sell_chunk"] = max(amount // 2, 1) if amount else 0
            return
        if f["side"] == "buy":
            if int(f["quote_lamports"]) >= 10_000_000:
                self.bought.add(mint)
            m = self._meta(mint, slot, kind == "probe")
            if kind == "probe":
                m["probe"] = True
            curve = state.curves.get(mint)
            if curve is not None:
                m["last_price"] = _price(curve)
            if kind == "add":
                m["adds"] += 1
                m["last_add_slot"] = slot
        else:
            if mint in self.bought and mint not in state.positions:
                self.roundtripped.add(mint)
                self.cooldown[mint] = slot + COOLDOWN_EXIT
                self.meta.pop(mint, None)

    def _pending_mint(self, state, mint):
        for p in state.pending.values():
            if p.order["mint"] == mint:
                return True
        return False

    def _pending_buy_cost(self, state):
        total = 0
        for p in state.pending.values():
            if p.order["side"] == "buy":
                total += int(p.order["quote_lamports"])
        return total

    # -- signal -------------------------------------------------------------
    def _window(self, mint, slot, width):
        rows = self.tape.get(mint) or []
        lo = slot - width
        buy_sol = sell_sol = buys = 0
        buyers = {}
        creator_sold = False
        max_sell = 0
        base_price = 0
        high_price = 0
        for r_slot, is_buy, sol, user, creator, price in rows:
            if r_slot <= lo:
                if price:
                    base_price = price
                continue
            if r_slot > slot:
                continue
            if price > high_price:
                high_price = price
            if is_buy:
                buy_sol += sol
                buys += 1
                buyers[user] = buyers.get(user, 0) + sol
            else:
                sell_sol += sol
                if sol > max_sell:
                    max_sell = sol
                if user == creator:
                    creator_sold = True
        return {
            "net": buy_sol - sell_sol, "buy_sol": buy_sol, "sell_sol": sell_sol,
            "buys": buys, "buyers": len(buyers),
            "largest_buyer": max(buyers.values()) if buyers else 0,
            "creator_sold": creator_sold, "max_sell": max_sell,
            "base_price": base_price, "high_price": high_price,
        }

    def _momentum_ok(self, state, mint, slot):
        """The full entry test; returns (score, window) or None."""
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return None
        rq = curve.real_quote_reserves
        if rq < RQ_MIN or rq > RQ_MAX:
            return None
        if curve.created_slot is None:
            if rq < RQ_MIN_NO_AGE:
                return None
        elif slot - curve.created_slot < MIN_AGE_SLOTS:
            return None
        w = self._window(mint, slot, FLOW_WINDOW)
        if w["net"] < max(FLOW_MIN, rq * FLOW_RQ_BPS // 10_000):
            return None
        if w["buys"] < MIN_BUYS or w["buyers"] < MIN_BUYERS:
            return None
        if w["buy_sol"] <= 0:
            return None
        if w["largest_buyer"] * 10_000 > w["buy_sol"] * MAX_BUYER_SHARE_BPS:
            return None
        if w["sell_sol"] * 10_000 > w["buy_sol"] * MAX_SELL_SHARE_BPS:
            return None
        if w["max_sell"] >= max(BIG_SELL_ENTRY_FLOOR, rq * BIG_SELL_ENTRY_RQ_BPS // 10_000):
            return None
        if w["creator_sold"]:
            return None
        price = _price(curve)
        base = w["base_price"]
        if not price or not base:
            return None
        if price * 10_000 < base * (10_000 + RUNUP_MIN_BPS):
            return None
        if price * 10_000 > base * (10_000 + RUNUP_MAX_BPS):
            return None
        if w["high_price"] and price * 10_000 < w["high_price"] * NEAR_HIGH_BPS:
            return None
        score = w["net"] * 10_000 // rq + w["buyers"] * 25
        return score, w

    # -- main decision ------------------------------------------------------
    def on_batch(self, state, batch):
        slot = batch["slot"]
        touched = self._ingest(state, batch)
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports()

        equity = state.cash + sum(
            _liquidation(state.curves[m], h.token_amount)
            for m, h in sorted(state.positions.items()) if m in state.curves)
        if equity > self.peak_equity:
            self.peak_equity = equity
        # Circuit breaker: no new main risk once equity is near the 50% line.
        breaker = self.peak_equity > 0 and equity * 100 < self.peak_equity * 55
        probe_breaker = self.peak_equity > 0 and equity * 100 < self.peak_equity * 52

        exits, adds, entries, probes = [], [], [], []
        open_cost = sum(h.cost_lamports for h in state.positions.values())
        exposure = open_cost + self._pending_buy_cost(state)
        main_held = 0
        probe_open = False
        for mint in sorted(state.positions):
            if self.meta.get(mint, {}).get("probe"):
                probe_open = True
            else:
                main_held += 1
        for p in state.pending.values():
            if p.order["side"] != "buy":
                continue
            kind = self.sent.get(p.order["client_id"], (None,))[0]
            if kind == "probe":
                probe_open = True
            elif p.order["mint"] not in state.positions:
                main_held += 1

        # 1) Exits first, always.
        for mint in sorted(state.positions):
            holding = state.positions[mint]
            curve = state.curves.get(mint)
            m = self._meta(mint, slot, False)
            if (curve is None or curve.complete or m["abandoned"]
                    or self._pending_mint(state, mint)):
                continue
            value = _liquidation(curve, holding.token_amount)
            if value < 2 * tx:
                # Dust: selling it cannot even pay its own tx fee.
                m["abandoned"] = True
                m["want_exit"] = False
                continue
            cost = holding.cost_lamports
            if value > m["peak"]:
                m["peak"] = value
            age = slot - m["entry_slot"]
            if m["probe"]:
                if (age >= PROBE_EXIT_SLOTS or age >= PROBE_HARD_SLOTS
                        or (cost and (value * 10_000 >= cost * (10_000 + PROBE_BAND_BPS)
                                      or value * 10_000 <= cost * (10_000 - PROBE_BAND_BPS)))):
                    m["want_exit"] = True
            elif not m["want_exit"] and cost > 0:
                ride = (curve.real_quote_reserves >= RIDE_RQ_MIN
                        and self._window(mint, slot, FLOW_WINDOW)["net"] > 0)
                trail = RIDE_TRAIL_BPS if ride else TRAIL_BPS
                big_sell = 0
                for e in batch["events"]:
                    if (e["event"] == "TradeEvent" and e["mint"] == mint
                            and not e["is_buy"]):
                        big_sell = max(big_sell, int(e["sol_amount"]))
                if value * 10_000 <= cost * STOP_BPS:
                    m["want_exit"] = True
                elif (m["peak"] * 10_000 >= cost * TRAIL_ARM_BPS
                        and value * 10_000 <= m["peak"] * trail):
                    m["want_exit"] = True
                elif age >= HARD_HOLD_SLOTS:
                    m["want_exit"] = True
                elif (not ride and value * 10_000 < cost * FADE_VALUE_BPS
                        and self._window(mint, slot, FADE_WINDOW)["net"] < FADE_NET):
                    m["want_exit"] = True
                elif (big_sell >= max(BIG_SELL_EXIT_FLOOR,
                                      curve.real_quote_reserves * BIG_SELL_EXIT_RQ_BPS // 10_000)
                        and value * 10_000 < cost * BIG_SELL_EXEMPT_BPS):
                    m["want_exit"] = True
                elif (not ride and age > TIME_EXIT_SLOTS
                        and value * 10_000 < cost * TIME_EXIT_VALUE_BPS):
                    m["want_exit"] = True
            if m["want_exit"]:
                amount = holding.token_amount
                if m["sell_chunk"]:
                    amount = min(amount, m["sell_chunk"])
                cid = self._cid("sell")
                self.sent[cid] = ("sell", mint, amount)
                exits.append({"side": "sell", "client_id": cid, "mint": mint,
                              "token_amount": amount,
                              "max_slippage_bps": SELL_SLIPPAGE_BPS})

        def buy_amount(state_, mint, target, floor):
            cap = state_.max_buy_lamports(mint) * 8 // 10
            room = EXPOSURE_CAP - exposure
            held = state_.positions.get(mint)
            if held is not None:
                room = min(room, POSITION_CAP - held.cost_lamports)
            else:
                room = min(room, POSITION_CAP)
            amount = min(target, cap, room, free - CASH_RESERVE - tx)
            return amount if amount >= floor else 0

        # 2) Pyramid adds on live momentum.
        if not breaker:
            for mint in sorted(state.positions):
                m = self.meta.get(mint)
                if (m is None or m["probe"] or m["want_exit"] or m["abandoned"]
                        or m["adds"] >= MAX_ADDS
                        or slot - m["last_add_slot"] < ADD_GAP_SLOTS
                        or slot < self.cooldown.get(mint, 0)
                        or self._pending_mint(state, mint)):
                    continue
                if self._momentum_ok(state, mint, slot) is None:
                    continue
                curve = state.curves[mint]
                price = _price(curve)
                if (m["last_price"] and price
                        and price * 10_000 < m["last_price"] * (10_000 - ADD_MAX_DROP_BPS)):
                    continue
                amount = buy_amount(state, mint, ADD_TARGET, MIN_MAIN_ORDER)
                if not amount:
                    continue
                cid = self._cid("add")
                self.sent[cid] = ("add", mint, amount)
                m["last_add_slot"] = slot  # gap applies to attempts, not just fills
                adds.append({"side": "buy", "client_id": cid, "mint": mint,
                             "quote_lamports": amount,
                             "max_slippage_bps": BUY_SLIPPAGE_BPS})
                free -= amount + tx
                exposure += amount

        # 3) Fresh entries, best flow first (mint breaks ties).
        if not breaker and main_held < MAX_MAIN_POSITIONS:
            ranked = []
            for mint in sorted(touched):
                if (mint in state.positions or self._pending_mint(state, mint)
                        or slot < self.cooldown.get(mint, 0)
                        or self.entries.get(mint, 0) >= MAX_ENTRIES_PER_MINT):
                    continue
                got = self._momentum_ok(state, mint, slot)
                if got is not None:
                    ranked.append((-got[0], mint))
            ranked.sort()
            for _, mint in ranked:
                if main_held >= MAX_MAIN_POSITIONS:
                    break
                amount = buy_amount(state, mint, ENTRY_TARGET, MIN_MAIN_ORDER)
                if not amount:
                    continue
                cid = self._cid("entry")
                self.sent[cid] = ("entry", mint, amount)
                self.entries[mint] = self.entries.get(mint, 0) + 1
                self._meta(mint, slot, False)
                entries.append({"side": "buy", "client_id": cid, "mint": mint,
                                "quote_lamports": amount,
                                "max_slippage_bps": BUY_SLIPPAGE_BPS})
                free -= amount + tx
                exposure += amount
                main_held += 1

        # 4) Guardrail probe, only when the round-trip pace is behind.
        elapsed = slot - (self.first_slot if self.first_slot is not None else slot)
        done_or_open = len(self.roundtripped | (self.bought & set(state.positions)))
        behind = done_or_open < ROUNDTRIP_GOAL and any(
            elapsed >= at and done_or_open < goal for at, goal in PACE)
        if (behind and not probe_open and not probe_breaker
                and state.committed_position_count() < 5
                and (main_held < MAX_MAIN_POSITIONS or elapsed >= 42_000)):
            cands = []
            for mint in sorted(touched):
                curve = state.curves.get(mint)
                if (curve is None or curve.complete or mint in state.positions
                        or mint in self.bought or self._pending_mint(state, mint)
                        or slot < self.cooldown.get(mint, 0)
                        or curve.real_quote_reserves < PROBE_RQ_MIN):
                    continue
                w = self._window(mint, slot, FLOW_WINDOW)
                price = _price(curve)
                if not price or not w["base_price"]:
                    continue
                move = abs(price - w["base_price"]) * 10_000 // w["base_price"]
                if move > PROBE_MAX_MOVE_BPS:
                    continue
                cands.append((-curve.real_quote_reserves, mint))
            cands.sort()
            for _, mint in cands:
                amount = buy_amount(state, mint, PROBE_TARGET, PROBE_MIN)
                if not amount:
                    continue
                cid = self._cid("probe")
                self.sent[cid] = ("probe", mint, amount)
                self._meta(mint, slot, True)
                probes.append({"side": "buy", "client_id": cid, "mint": mint,
                               "quote_lamports": amount,
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                break

        orders = (exits + adds + entries + probes)[:MAX_ORDERS_PER_REPLY]
        # Orders cut by the reply cap must not linger as phantom bookkeeping.
        kept = {o["client_id"] for o in orders}
        for group in (exits, adds, entries, probes):
            for o in group:
                if o["client_id"] not in kept:
                    kind = self.sent.pop(o["client_id"], (None,))[0]
                    if kind == "entry" and self.entries.get(o["mint"], 0) > 0:
                        self.entries[o["mint"]] -= 1
        return orders


_rider = Rider()


def on_batch(state, batch):
    return _rider.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
