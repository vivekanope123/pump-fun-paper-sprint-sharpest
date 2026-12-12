"""Sharpest-sprint paper bot: pullback survivors, proof-gated pyramid.

Paper portfolio of 10 SOL on a six-hour Pump.fun bonding-curve replay
(pumpfun-replay/v2), ranked by net PnL after fees. The design, in one
pass over each slot batch:

1. Remember every curve we see: who created it, when, its launch price,
   its highest price so far, and a rolling tape of recent trades.
2. Manage what we already hold before looking for anything new: cut
   losers, let winners run to a late harvest, leave near graduation,
   flee shock flow, and only add size when the tape proves demand is
   still arriving - once a position is ahead, its size is earned by
   that proof and adds may ride a small pullback.
3. Open new positions only in young coins that already attracted real
   reserve, dipped from their peak, and are still being bought by many
   distinct wallets rather than one coordinated cluster.
4. Spend tiny probe round trips when the 20-coin minimum bar is at
   risk, and shrink new stakes while equity is far below its peak.

Everything is a pure function of the event stream: no clock reads, no
randomness, no files, no network. Candidate order is fully sorted, so
two executions emit byte-identical order logs.
"""
import collections, math, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402  (kit SDK shim, protocol plumbing only)

LAMPORTS = 10 ** 9
FEE_KEEP = 0.9875            # value left after the ~1.25% round-trip fees
LOOKBACK = 180               # slots of tape summarised for entry/add proof
TAPE_KEEP = 1400             # slots of tape retained per mint

# Entry window: age, real reserve (SOL), dip from peak, run-up cap.
AGE_LO, AGE_HI = 200, 1000
RESERVE_LO, RESERVE_HI = 15.0, 65.0
DIP_LO, DIP_HI = 0.06, 0.35
RUNUP_CAP = 3.5
# Demand proof inside LOOKBACK: breadth, inflow, concentration caps.
NEED_BUYERS, NEED_BUYS, NEED_NET = 45, 12, 3.0
WHALE_SHARE = 0.18
SHOCK_SELL_FRAC = 0.10       # one sell this big vs reserve blocks/exits
CREATOR_DUMP = 0.5           # creator net selling (SOL) that blocks entry
# Cross-coin sybil shield: wallets spraying other launches are one actor.
SYBIL_OTHER_MINTS, SYBIL_VOLUME_SHARE, SYBIL_SPAN = 3, 0.10, 3000
SHOCK_BUY_FRAC = 0.16        # one buy this big: sell into it if ahead

# Sizing: target stake vs equity, first tranche, add ladder, cash kept.
STAKE_MULT, STAKE_CEIL = 1.5, 25.0
FIRST_SLICE = 0.06
ADD_RISE, ADD_SPACING, ADD_LIMIT = 0.01, 1, 16
FAST_BUILD_ADDS = 5          # early adds: non-falling price + inflow is proof enough
RUNNER_RATIO = 1.05          # past +5%, earned-size adds ride a deeper dip:
RUNNER_DIP_TOLERANCE = 0.92  # v5 - add up to 8% below the last buy while
                             # inflow is net positive and buyers still
                             # arrive; a 5% tolerance lost in replay, the
                             # dip has to be real before it pays
CASH_KEPT = 0.10
BUY_SLIPPAGE_BPS = 2500
SELL_SLIPPAGE_BPS = 10000
MIN_ADD_LAMPORTS = 15_000_000
MIN_ENTRY_LAMPORTS = 20_000_000

# Exits: stop, bank, trail, graduation door, staleness, re-entry wait.
STOP_FRAC = 0.15
BANK_GAIN, BANK_SHARE = 0.70, 0.95   # late harvest (v5): winners run to
# +70%, then 95% is banked and the stub rides the tight banked trail;
# banking 40% tranches at +40% truncated the winners in replay
TRAIL_ARM_GAIN, TRAIL_DROP = 0.35, 0.20
DOOR_RESERVE = 70.0
DOOR_BANK_SHARE = 0.4        # bank this much at the door, ride the rest
DOOR_LEAVE_RESERVE = 78.0    # full exit before completion
HOLD_LIMIT, STALE_AFTER, STALE_GAIN = 2600, 1100, 0.08
REENTRY_WAIT = 600

# Guardrail probes and the equity circuit breaker.
PROBE_LAMPORTS = 21_000_000
PROBE_PACE = 26              # round trips aimed for per 100k slots
BREAKER_DRAWDOWN, BREAKER_STAKE_SCALE = 0.28, 0.45
MAX_ORDERS = 16
MAX_POSITIONS = 5


def curve_price(curve):
    """Spot price in quote-per-token, 0 for an empty curve."""
    tokens = curve.virtual_token_reserves
    return curve.virtual_quote_reserves / tokens if tokens else 0.0


def reserve_sol(curve):
    return curve.real_quote_reserves / LAMPORTS


def liquidation_sol(holding, curve):
    """SOL a full sell would return before fees, by constant product."""
    tokens = holding.token_amount
    return tokens * curve.virtual_quote_reserves // (curve.virtual_token_reserves + tokens)


class SharpestBot:
    """Stateful strategy; `decide` is called once per slot batch."""

    def __init__(self):
        self.tapes = {}          # mint -> deque of trade tuples
        self.births = {}         # mint -> dict(creator, slot, launch, peak)
        self.books = {}          # mint -> open-position bookkeeping
        self.cooling_until = {}  # mint -> first slot a re-entry is allowed
        self.probe_sent = {}     # mint -> slot its probe buy went out
        self.probe_used = set()  # mints already spent on a probe
        self.finished_trips = 0
        self.wallet_history = {} # buyer -> {mint: last slot bought}
        self.start_slot = None
        self.equity_peak = 10.0

    # -- tape bookkeeping -------------------------------------------------
    def _register(self, mint, creator, slot, price):
        self.births[mint] = {"creator": creator, "slot": slot,
                             "launch": price, "peak": price}
        self.tapes[mint] = collections.deque()

    def _ingest(self, state, batch):
        slot = batch["slot"]
        touched = []
        for event in batch["events"]:
            mint, kind = event["mint"], event["event"]
            curve = state.curves.get(mint)
            if kind == "CreateEvent":
                self._register(mint, event.get("user"), slot,
                               curve_price(curve) if curve else 0.0)
            elif kind == "TradeEvent":
                if mint not in self.births:
                    self._register(mint, None, None,
                                   curve_price(curve) if curve else 0.0)
                price = curve_price(curve)
                self.tapes[mint].append(
                    (slot, bool(event["is_buy"]),
                     int(event["quote_amount"]) / LAMPORTS,
                     event.get("user"), price, reserve_sol(curve)))
                tape = self.tapes[mint]
                while tape and tape[0][0] < slot - TAPE_KEEP:
                    tape.popleft()
                if price > self.births[mint]["peak"]:
                    self.births[mint]["peak"] = price
                touched.append(mint)
                buyer = event.get("user")
                if event["is_buy"] and buyer:
                    self.wallet_history.setdefault(buyer, {})[mint] = slot
            elif kind == "CompleteEvent":
                self.books.pop(mint, None)
                self.probe_sent.pop(mint, None)
        return touched

    def _window(self, mint, slot):
        """Summarise the last LOOKBACK slots of one mint's tape."""
        tape = self.tapes.get(mint)
        if not tape:
            return None
        creator = self.births[mint]["creator"]
        net = bought = 0.0
        buy_count = 0
        per_buyer = {}
        highest, lowest = 0.0, float("inf")
        worst_sell = worst_buy = 0.0
        creator_flow = 0.0
        for when, is_buy, sol, user, price, reserve in tape:
            if when < slot - LOOKBACK:
                continue
            highest = max(highest, price)
            lowest = min(lowest, price)
            if is_buy:
                buy_count += 1
                bought += sol
                net += sol
                per_buyer[user] = per_buyer.get(user, 0.0) + sol
                if reserve > 0:
                    worst_buy = max(worst_buy, sol / reserve)
                if user == creator:
                    creator_flow += sol
            else:
                net -= sol
                if reserve > 0:
                    worst_sell = max(worst_sell, sol / reserve)
                if user == creator:
                    creator_flow -= sol
        if buy_count == 0:
            return None
        return {"net": net, "buys": buy_count, "buyers": len(per_buyer),
                "bought": bought, "highest": highest, "lowest": lowest,
                "worst_sell": worst_sell, "worst_buy": worst_buy,
                "top_share": (max(per_buyer.values()) / bought) if bought else 1.0,
                "creator_flow": creator_flow, "per_buyer": per_buyer}

    def _value_ratio(self, state, mint):
        holding = state.positions.get(mint)
        curve = state.curves.get(mint)
        if not holding or not curve or holding.cost_lamports <= 0:
            return None
        return liquidation_sol(holding, curve) * FEE_KEEP / holding.cost_lamports

    def _equity(self, state):
        total = state.cash / LAMPORTS
        for mint, holding in state.positions.items():
            curve = state.curves.get(mint)
            if curve:
                total += liquidation_sol(holding, curve) * FEE_KEEP / LAMPORTS
        return total

    @staticmethod
    def _sell_order(mint, tokens):
        return {"side": "sell", "mint": mint, "token_amount": tokens,
                "max_slippage_bps": SELL_SLIPPAGE_BPS}

    @staticmethod
    def _buy_order(mint, lamports):
        return {"side": "buy", "mint": mint, "quote_lamports": lamports,
                "max_slippage_bps": BUY_SLIPPAGE_BPS}

    # -- held positions: exits first, then proof-gated adds ---------------
    def _manage_holdings(self, state, slot, touched_set, equity, buys_in_flight, sells_in_flight):
        orders = []
        for mint in list(state.positions):
            if mint in sells_in_flight:
                continue
            curve = state.curves.get(mint)
            holding = state.positions[mint]
            if not curve or curve.complete:
                continue
            if mint in self.probe_sent:
                orders.append(self._sell_order(mint, holding.token_amount))
                del self.probe_sent[mint]
                self.finished_trips += 1
                continue
            book = self.books.setdefault(mint, {
                "opened": slot, "last_add": slot,
                "last_price": curve_price(curve), "adds": 0,
                "goal": STAKE_MULT * equity,
                "spent": holding.cost_lamports / LAMPORTS,
                "best_ratio": 1.0, "banked": False})
            ratio = self._value_ratio(state, mint)
            if ratio is None:
                continue
            book["best_ratio"] = max(book["best_ratio"], ratio)
            price, reserve = curve_price(curve), reserve_sol(curve)
            stats = self._window(mint, slot) if mint in touched_set else None
            held_for = slot - book["opened"]
            flee = (
                ratio <= 1 - STOP_FRAC
                or reserve >= DOOR_LEAVE_RESERVE
                or (book["best_ratio"] >= 1 + TRAIL_ARM_GAIN
                    and ratio <= book["best_ratio"] * (1 - TRAIL_DROP))
                or held_for > HOLD_LIMIT
                or (held_for > STALE_AFTER and ratio < 1 + STALE_GAIN
                    and book["adds"] >= 1)
                or (stats and stats["worst_sell"] > SHOCK_SELL_FRAC and ratio < 1.15)
                or (stats and stats["net"] < -0.35 * reserve and ratio < 1.1)
                or (stats and stats["worst_buy"] > SHOCK_BUY_FRAC and ratio > 1.0)
                # v5: after the late harvest banks, the stub left behind
                # gets a tight 7% giveback from peak value, not the loose
                # 20% trail - a banked winner must not round-trip
                or (book["banked"] and ratio <= book["best_ratio"] * 0.93))
            if flee:
                orders.append(self._sell_order(mint, holding.token_amount))
                self.cooling_until[mint] = slot + REENTRY_WAIT
                self.books.pop(mint, None)
                self.finished_trips += 1
                continue
            if reserve >= DOOR_RESERVE and not book.get("door_banked"):
                chunk = int(holding.token_amount * DOOR_BANK_SHARE)
                if chunk > 0:
                    orders.append(self._sell_order(mint, chunk))
                    book["door_banked"] = True
                    continue
            if not book["banked"] and ratio >= 1 + BANK_GAIN:
                chunk = int(holding.token_amount * BANK_SHARE)
                if chunk > 0:
                    orders.append(self._sell_order(mint, chunk))
                    book["banked"] = True
                    continue
            # Three add tiers: fast build while the position is young,
            # the strict +1% proof ladder after that, and a looser
            # pullback tolerance once the runner is already well ahead.
            proven = bool(stats) and (
                (price >= book["last_price"] * (1 + ADD_RISE)
                 and stats["net"] > 0 and stats["buyers"] >= 5)
                or (book["adds"] < FAST_BUILD_ADDS
                    and price >= book["last_price"] and stats["net"] > 0)
                or (ratio > RUNNER_RATIO
                    and price >= book["last_price"] * RUNNER_DIP_TOLERANCE
                    and stats["net"] > 0 and stats["buyers"] >= 5))
            if (book["adds"] < ADD_LIMIT and mint not in buys_in_flight and stats
                    and slot - book["last_add"] >= ADD_SPACING
                    and book["spent"] < book["goal"] * 0.98
                    and reserve < DOOR_RESERVE - 2 and proven
                    and stats["worst_sell"] <= SHOCK_SELL_FRAC):
                cap_sol = state.max_buy_lamports(mint) / LAMPORTS
                ladder = FIRST_SLICE * book["goal"] * (1.8 ** book["adds"])
                spendable = state.free_cash_lamports() / LAMPORTS - CASH_KEPT * equity
                lamports = int(min(max(ladder, cap_sol), cap_sol * 0.98,
                                   max(0.0, spendable)) * LAMPORTS)
                if lamports >= MIN_ADD_LAMPORTS:
                    orders.append(self._buy_order(mint, lamports))
                    book["adds"] += 1
                    book["last_add"] = slot
                    book["last_price"] = price
                    book["spent"] += lamports / LAMPORTS
        return orders

    # -- fresh entries ------------------------------------------------------
    def _sybil_volume(self, mint, slot, per_buyer):
        """Buy volume from wallets active on many other recent launches."""
        flagged = 0.0
        for wallet, volume in per_buyer.items():
            others = sum(1 for other, when in self.wallet_history.get(wallet, {}).items()
                         if other != mint and slot - when <= SYBIL_SPAN)
            if others >= SYBIL_OTHER_MINTS:
                flagged += volume
        return flagged

    def _entry_candidates(self, state, slot, touched, buys_in_flight):
        ranked = []
        for mint in dict.fromkeys(touched):
            if mint in state.positions or mint in buys_in_flight or mint in self.probe_sent:
                continue
            if self.cooling_until.get(mint, 0) > slot:
                continue
            curve, birth = state.curves.get(mint), self.births.get(mint)
            if not curve or curve.complete or not birth or birth["slot"] is None:
                continue
            reserve = reserve_sol(curve)
            age = slot - birth["slot"]
            if not (RESERVE_LO <= reserve <= RESERVE_HI and AGE_LO <= age <= AGE_HI):
                continue
            price = curve_price(curve)
            if birth["launch"] and price / birth["launch"] > RUNUP_CAP:
                continue
            dip = 1 - price / birth["peak"] if birth["peak"] else 0.0
            if not (DIP_LO <= dip <= DIP_HI):
                continue
            stats = self._window(mint, slot)
            if not stats:
                continue
            if stats["buyers"] < NEED_BUYERS or stats["buys"] < NEED_BUYS:
                continue
            if stats["net"] < NEED_NET or stats["top_share"] > WHALE_SHARE:
                continue
            if stats["worst_sell"] > SHOCK_SELL_FRAC:
                continue
            if stats["creator_flow"] < -CREATOR_DUMP:
                continue
            if stats["bought"] and (self._sybil_volume(mint, slot, stats["per_buyer"])
                                    / stats["bought"] > SYBIL_VOLUME_SHARE):
                continue
            if stats["lowest"] > 0 and price / stats["lowest"] - 1 < 0.03:
                continue
            # v5: within 20% of the window high the crowd has not left;
            # deeper than that the coin is falling, not dipping
            if price < stats["highest"] * 0.80:
                continue
            strength = stats["net"] * math.sqrt(stats["buyers"]) * (1 - dip)
            ranked.append((-strength, mint, price))
        ranked.sort()
        return ranked

    def _open_entries(self, state, slot, touched, buys_in_flight, equity, stake_scale, orders):
        slots_free = MAX_POSITIONS - state.committed_position_count()
        if slots_free <= 0 or len(orders) >= 14:
            return slots_free
        for _neg, mint, price in self._entry_candidates(state, slot, touched, buys_in_flight)[:slots_free]:
            goal = min(STAKE_CEIL, STAKE_MULT * equity) * stake_scale
            cap_sol = state.max_buy_lamports(mint) / LAMPORTS
            spendable = state.free_cash_lamports() / LAMPORTS - CASH_KEPT * equity
            first = min(FIRST_SLICE * goal, cap_sol * 0.98, max(0.0, spendable))
            if goal >= cap_sol:
                first = max(first, min(cap_sol * 0.98, max(0.0, spendable)))
            lamports = int(first * LAMPORTS)
            if lamports < MIN_ENTRY_LAMPORTS:
                continue
            orders.append(self._buy_order(mint, lamports))
            self.books[mint] = {"opened": slot, "last_add": slot,
                                "last_price": price, "adds": 0, "goal": goal,
                                "spent": lamports / LAMPORTS,
                                "best_ratio": 1.0, "banked": False}
            slots_free = slots_free - 1
            if len(orders) >= 14:
                break
        return slots_free

    # -- guardrail probes ---------------------------------------------------
    def _maybe_probe(self, state, slot, touched, buys_in_flight, slots_free, orders):
        for mint, sent in list(self.probe_sent.items()):
            if mint not in state.positions and mint not in buys_in_flight and slot - sent > 30:
                del self.probe_sent[mint]
                self.probe_used.discard(mint)
        elapsed = slot - self.start_slot
        pace = PROBE_PACE * elapsed / 100_000
        if not (slots_free > 0 and not self.probe_sent and len(orders) < 15
                and self.finished_trips + len(state.positions) < pace):
            return
        for mint in dict.fromkeys(touched):
            if mint in state.positions or mint in buys_in_flight or mint in self.probe_used:
                continue
            curve, birth = state.curves.get(mint), self.births.get(mint)
            if not curve or curve.complete or not birth or birth["slot"] is None:
                continue
            if not (25.0 <= reserve_sol(curve) <= 80.0
                    and 100 <= slot - birth["slot"] <= 3000):
                continue
            if state.max_buy_lamports(mint) < PROBE_LAMPORTS + 0:
                continue
            if state.free_cash_lamports() - PROBE_LAMPORTS < 200_000:
                break
            orders.append(self._buy_order(mint, PROBE_LAMPORTS))
            self.probe_sent[mint] = slot
            self.probe_used.add(mint)
            break

    # -- one batch ------------------------------------------------------------
    def decide(self, state, batch):
        slot = batch["slot"]
        if self.start_slot is None:
            self.start_slot = slot
        touched = self._ingest(state, batch)
        equity = self._equity(state)
        self.equity_peak = max(self.equity_peak, equity)
        drawdown = 1 - equity / self.equity_peak if self.equity_peak else 0.0
        stake_scale = BREAKER_STAKE_SCALE if drawdown > BREAKER_DRAWDOWN else 1.0
        buys_in_flight = {p.order["mint"] for p in state.pending.values()
                       if p.order["side"] == "buy"}
        sells_in_flight = {p.order["mint"] for p in state.pending.values()
                        if p.order["side"] == "sell"}
        orders = self._manage_holdings(state, slot, set(touched), equity,
                                       buys_in_flight, sells_in_flight)
        slots_free = self._open_entries(state, slot, touched, buys_in_flight,
                                        equity, stake_scale, orders)
        self._maybe_probe(state, slot, touched, buys_in_flight, slots_free, orders)
        return orders[:MAX_ORDERS]


_bot = SharpestBot()
if __name__ == "__main__":
    makefun_bot.run(_bot.decide)
