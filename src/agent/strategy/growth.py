"""Match installed construction to independently funded public and private work."""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date
from math import isfinite
from statistics import median

from agent.strategy.config import cfg, profile

STOCK_WINDOW = 5
PAID_WINDOW = 3


@dataclass(frozen=True)
class ConstructionFunding:
    unit: float
    public_flow: float
    private_flow: float
    free_cash: float
    draw: float
    public_points: float
    private_points: float
    target: float
    planned_public: float
    current: float
    utilization: float
    pressure: float
    staffed: dict[str, float] = field(default_factory=dict)
    hiring: dict[str, float] = field(default_factory=dict)
    stocks: dict[str, float] = field(default_factory=dict)
    misses: tuple[tuple[float, float], ...] = ()
    public_draw_cut: float = 0.
    private_draw_cut: float = 0.
    payroll_shock_weekly: float = 0.
    payroll_reserve_weekly: float = 0.
    paid_history: tuple[float, ...] = ()
    paid_private_points: float = 0.
    refill_expense: float = 0.
    private_expansion_points: float = 0.
    short_public_points: float = 0.
    short_public_cash: float = 0.
    capacity_multiplier: float = 1.
    private_history: tuple = ()

    @property
    def gap(self):
        return max(0., self.target - self.current)

    def report(self):
        data = {k: v for k, v in vars(self).items() if valid(v)}
        return {**data, "gap": self.gap, "hiring_levels": sum(self.hiring.values())}

    def history(self):
        return dict(public_flow=self.public_flow, private_flow=self.private_flow, unit=self.unit,
                    staffed=self.staffed, stocks=dict(self.stocks), misses=self.misses,
                    paid_history=self.paid_history, planned_public=self.planned_public,
                    private_history=self.private_history)


def valid(n):
    return isinstance(n, (float, int)) and not isinstance(n, bool) and isfinite(n)


def net_bill(country):
    """Construction expense on the treasury's cash basis for this week."""
    return country["construction_goods"] - country["investment_income"]


def imminent_payroll(world, policy):
    """One review cycle's exposure to a change of the normal wage base."""
    rule = policy.get("reform_payroll")
    vote = world.country.get("law_enactment")
    if not rule or not vote:
        return 0.
    current = world.laws.get(rule["group"])
    phase = rule["final_phase"]
    days, chance = vote.get("remaining_days"), vote.get("success")
    today = world.date
    until_review = monthrange(today.year, today.month)[1] - today.day + 1
    if (not current or current.key != rule["current"] or vote.get("law") != rule["proposed"]
            or vote.get("phase") != f"enactment_phase_{phase}" or vote.get("phase_number") != phase
            or not valid(days) or not 0 <= days <= until_review
            or not valid(chance) or not 0 < chance <= 1):
        return 0.
    wages = [world.country.get(key) for key in ("government_wages", "military_wages")]
    if not all(valid(n) and n > 0 for n in wages):
        return 0.
    return sum(wages) * rule["increase_share"]


def stock_misses(old, day, cash, pool):
    """Weekly spending above the prior month's forecast, net of transfers.

    A project finishing early can temporarily move a bill from government
    to the pool. Only losses also visible in the combined accounts count.
    A missing month, reload or partial interval starts a new window.
    """
    stocks = old.get("stocks") or {}
    days = day - stocks.get("day", day)
    if not 21 <= days <= 42:
        return ()
    public = stocks["public_net"] - (cash - stocks["cash"]) * 7 / days
    private = stocks["private_net"] - (pool - stocks["pool"]) * 7 / days
    loss = max(0., public + private)
    miss = min(loss, max(0., public)), min(loss, max(0., private))
    history = tuple((x, y) for x, y in old.get("misses", ()))
    return (*history, miss)[-STOCK_WINDOW:]


def hiring_levels(gd, world, previous):
    """Count vacancies only where a sector is filling or newly observed.

    A new level does not immediately produce its full construction points.
    Repeatedly buying its missing capacity overpays when employment catches
    up. Release the reservation if hiring stalls, even in just one state.
    """
    from agent.strategy.materials import SECTOR, frame
    staffed, hiring = {}, {}
    for state in world.states:
        row = state.buildings.get(SECTOR)
        if not row or not row.levels or not valid(row.employment):
            continue
        key = str(state.id)
        filled = row.levels * min(1., max(0., row.employment))
        staffed[key] = filled
        if (state.isolated or state.labor <= 0 or filled >= row.levels or
                (valid(previous.get(key)) and filled <= previous[key])):
            continue
        workers = sum(gd.pms[frame(gd, row)]["employment"].values())
        if workers > 0:
            hiring[key] = min(row.levels - filled, state.labor / workers)
    return staffed, hiring


def _sector_capacity(gd, world, policy):
    """Calibrate marginal points from installed, staffed frames and current orders.

    The GDP modifier supplies up to ten national points independently of
    sectors. Incomplete observations cannot establish extra private capacity.
    The ledger still prices each actual method and subtracts pending levels.
    """
    from agent.strategy.materials import SECTOR
    rates = cfg()["construction"]["points_per_level"]
    limit = profile(world)["industrialization"]["input_buy_sell_limit"]
    nominal = staffed = room = 0.
    for state in world.states:
        row = state.buildings.get(SECTOR)
        if not row or not row.levels:
            continue
        pm = next((p for p in row.current_pms if p in rates), None)
        if not pm or not valid(row.employment) or not 0 <= row.employment <= 1:
            return 1., 0.
        nominal += row.levels * rates[pm]
        staffed += row.levels * row.employment * rates[pm]
        if state.isolated or row.employment < policy["min_staffing"]:
            continue
        available = []
        for good, quantity in gd.pms[pm]["inputs"].items():
            market = world.prices.get(good, {})
            buy, sell, price = (market.get(k) for k in ("buy", "sell", "price"))
            if not all(valid(n) and n > 0 for n in (buy, sell, price)):
                break
            available.append((sell * limit - buy) / quantity)
        else:
            if available:
                room = max(room, min(available) * rates[pm])
    if not staffed:
        return 1., 0.
    multiplier = (world.country["construction"] - 10) / staffed
    if not .85 <= multiplier <= 1.5:
        return 1., 0.
    multiplier = max(1., multiplier)
    # Effective throughput scales the inputs and the output of a frame by
    # the same factor. The ratio of available orders to points stays fixed.
    return multiplier, room if staffed >= nominal * policy["min_staffing"] else 0.


def paid_queue_speed(queue, count, used):
    """Return a measured speed only for a reconciled active list with waiting work."""
    if not queue or len(queue) != count or any(type(r.get("under_construction")) is not bool for r in queue):
        return None
    active = [r.get("points") for r in queue if r["under_construction"]]
    if (not active or len(active) == len(queue) or not valid(used)
            or not all(valid(n) and n > 0 for n in active)
            or abs(sum(active) - used) > .01 * (1 + len(active))):
        return None
    return median(active)


def _private_backlog(world, old, day, speed, unit, private_limit, policy, spec):
    """Confirm actual paid throughput and spare slots, independently of the treasury."""
    c = world.country
    used, total, private = c["construction_used"], c["construction"], c["private_construction_used"]
    gross, paid = c["construction_goods"], c["investment_income"]
    gov = c.get("government_construction_used")
    if (not total * spec["min_utilization"] <= used <= total + .05 or gross <= 0 or not valid(gov)
            or abs(gov + private - used) > .05 or c.get("construction_paused") is not False
            or not c["queue_private"] or not c["private_allocation"] or paid > min(c["income"], gross + .01)):
        return (), 0.
    # The material bill and reimbursement may settle in different frames.
    # Only the smaller of the debit, reimbursement and actual usage counts.
    settled = min(private, min(paid, gross - c["government_construction_goods"]) * used / gross)
    if settled / total < private_limit + spec["excess_share"]:
        return (), 0.
    queue = getattr(world, "private_queue", None)
    if queue is not None:
        # Waiting projects establish demand only. Never add their quoted
        # speed to observed work or treat it as a paid material purchase.
        speed = paid_queue_speed(queue, c["queue_private"], private)
        if speed is None:
            return (), 0.
    stocks = old.get("stocks") or {}
    pool = c["investment_pool"]
    days = day - stocks.get("day", day)
    adjacent = 21 <= days <= 42 and valid(stocks.get("pool"))
    change = (pool - stocks["pool"]) * 7 / days if adjacent else 0.
    previous = old.get("private_history", ()) if adjacent else ()
    if previous and previous[-1][-1] != c["private_allocation"]:
        previous = ()
    history = (*previous, (speed, change, c["investment_pool_change"], c["private_allocation"]))[-PAID_WINDOW:]
    if len(history) < PAID_WINDOW or change <= 0 or c["investment_pool_change"] <= 0:
        return history, 0.
    # Use achieved stock growth, not just a large cash pile or a forecast.
    net = min(change, c["investment_pool_change"], median(x[1] for x in history),
              median(x[2] for x in history), sum(x[1] for x in history) / len(history))
    # An empty public queue loses the active project's measured speed.
    # Recover it only from consecutive observations of the same busy market.
    slot_speed = median(x[0] for x in history)
    if queue is not None:
        slot_speed = min(slot_speed, speed)
    slots = slot_speed * c["queue_private"] * policy["private_slot_use"]
    return history, max(0., min(slots, private + net * spec["net_flow_share"] / unit))


def estimate(world, treasury, previous, legal_capacity, rate, speed, committed, *, gd=None):
    policy = profile(world).get("construction_finance")
    if not policy or treasury.emergency:
        return None
    c = world.country
    required = ("income", "construction", "construction_used", "government_construction_goods",
                "construction_goods", "investment_pool", "investment_pool_change", "investment_income",
                "private_construction_used", "private_allocation", "queue_private")
    if any(not valid(c.get(k)) or (k != "investment_pool_change" and c[k] < 0) for k in required):
        return None
    total, used = c["construction"], c["construction_used"]
    if total <= 0 or not 0 <= c["private_allocation"] <= 1 or not rate:
        return None
    # A temporary reduction in spending is not a new source of recurring
    # revenue. Smooth the balance *before* government construction and exclude
    # any unmatched private reimbursement.
    old = previous.get("construction_funding") or {}
    # Preserve the opening month's initial allocation, but an interrupted
    # queue with zero usage must not be mistaken for a fresh start.
    if not used and not (old or world.government_queue or c["queue_private"] or c.get("construction_paused")):
        return None
    weight = policy["monthly_weight"]
    def smooth(key, now):
        prior = old.get(key)
        return now if not valid(prior) else prior * (1 - weight) + now * weight

    # The reported public/private split changes when a job finishes, while
    # the treasury and the pool still contain the last reimbursement. Remove
    # the same transfer from one account that we restore to the other.
    private_bill = c["investment_income"]
    free = treasury.balance + net_bill(c) - committed
    public_flow = smooth("public_flow", free)
    # The private account is NOT revenue for the player. Its net change is
    # after investment expenses. Add back the observed reimbursement once.
    contribution = max(0., c["investment_pool_change"] + private_bill)
    private_flow = smooth("private_flow", contribution)
    # A sharp rise in materials is priced immediately; a fall takes time.
    observed = max(rate, policy["unit_floor"])
    unit = max(observed, smooth("unit", observed))
    war = bool(world.wars or world.threatened)
    # Material expenses fall when work is temporarily idle. Restoring the
    # queue also restores the bill. Include only the idle points government
    # can use, without charging twice for work already in the gross bill.
    occupied_public = max(0., used - c["private_construction_used"])
    refill = max(0., min(total - used, legal_capacity - occupied_public))
    refill_expense = min(refill * unit, max(0., total * unit - c["construction_goods"]))
    full_expenses = treasury.expenses + refill_expense
    reserve = max(treasury.reserve, policy["war_weeks" if war else "cash_weeks"] * full_expenses)
    surplus = max(0., treasury.cash - reserve)
    domestic = max(0, c["income"] - c["investment_income"])
    draw = min(surplus / policy["draw_weeks"], domestic * policy["max_income_draw"])
    if war:
        draw *= .5
    # Month-start balances overstate available cash after multiple public
    # projects finish. Limit sustained overruns to reducing discretionary
    # withdrawals. Never capitalize windfalls or reduce recurring flows.
    day = date(world.date.year, world.date.month, world.date.day).toordinal()
    prior = (old.get("stocks") or {}).get("day")
    adjacent = valid(prior) and 21 <= day - prior <= 42
    pool = c["investment_pool"]
    misses = stock_misses(old, day, treasury.cash, pool)
    public_cut = private_cut = 0.
    if len(misses) == STOCK_WINDOW:
        public_cut = min(draw, median(x for x, _ in misses))
        draw -= public_cut
    # Keep room for the payroll of new sectors and for essential buildings.
    operating_margin = domestic * policy["operating_margin"]
    public_budget = max(0., min(public_flow, free + domestic * .03) + draw - operating_margin)
    public_points = public_budget / unit
    private_points = unadjusted_private = paid_points = 0.
    paid_history = ()
    queue = getattr(world, "private_queue", None)
    if (private_bill > 0 and contribution > 0 and pool > 0 and (queue is None or queue)
            and c["queue_private"] > 0 and c["private_allocation"] > 0 and c["private_construction_used"] > 0):
        # At the reserve boundary stop drawing on the stock, not on the
        # recurring contributions. Scale those down as funded weeks run
        # out, so a single settlement cannot hand a whole slot back and forth.
        weeks = policy["pool_reserve_weeks"]
        current_flow = min(contribution, private_flow, pool / max(1, weeks))
        retained = max(0., pool - max(private_bill, private_flow) * weeks)
        pool_draw = min(retained / policy["pool_draw_weeks"], current_flow * policy["max_private_draw"])
        if len(misses) == STOCK_WINDOW:
            private_cut = min(pool_draw, median(y for _, y in misses))
            pool_draw -= private_cut
        funded = (current_flow + pool_draw) / unit
        # A large investment fund without private projects cannot use extra
        # sectors. Cap by actual slots and a bounded increase over real usage.
        slots = speed * c["queue_private"] * policy["private_slot_use"]
        ramp = c["private_construction_used"] + max(speed, total * .28)
        private_points = min(funded, slots, ramp)
        unadjusted_private = min(funded + private_cut / unit, slots, ramp)
        # A thin pool can still settle substantial private work every week.
        # Use only sustained, already reimbursed and occupied slots. This
        # evidence supports installed sectors, never an additional sector.
        paid = min(private_bill, contribution, c["private_construction_used"] * unit)
        recent = old.get("paid_history", ()) if adjacent else ()
        paid_history = (*recent, paid)[-PAID_WINDOW:]
        if len(paid_history) == PAID_WINDOW:
            paid_points = min(min(median(paid_history), paid, private_flow) / unit, slots)
    private_limit = max(c["private_allocation"], policy["max_private_share"])
    # The government must be able to fund the residual share at the
    # expanded capacity, not just at today's installed capacity.
    def capacity(public, private):
        combined = public + private
        return min(combined, public / (1 - private_limit)) if private_limit < 1 else combined

    target = capacity(public_points, private_points)
    shock = imminent_payroll(world, policy)
    # A prospective wage rise is not a cash debit or a legal prerequisite.
    # Count the existing margin and spendable headroom only once, and only
    # trim *additional* capacity. Existing public jobs and private funds keep
    # their normal allocation. An enacted law is already in observed wages.
    headroom = min(free, public_flow) + draw - net_bill(c)
    payroll_reserve = max(0., shock - max(operating_margin, headroom))
    if payroll_reserve and target > total:
        target = max(total, capacity(max(0, public_points - payroll_reserve / unit), private_points))
    private_points = max(private_points, paid_points)
    unadjusted_private = max(unadjusted_private, paid_points)
    target = max(target, min(total, capacity(public_points, private_points)))
    utilization = min(1., used / total)
    if utilization < policy["min_utilization"] or treasury.cash <= reserve:
        target = min(total, target)
    # When the private queue is full and can pay for more, deliberately leave
    # points for it. If private work dries up, reclaim points at the next scan.
    max_private = min(private_points, total * private_limit)
    planned = min(legal_capacity, max(total - max_private, public_points))
    if private_cut:
        # A lower expansion target must not shift unfunded work from
        # existing private projects onto the treasury.
        prior_need = total - min(unadjusted_private, total * private_limit)
        affordable = max(0., min(public_flow, free) + draw) / unit
        planned = min(planned, max(prior_need, affordable))
    if utilization < policy["min_utilization"]:
        planned = legal_capacity
    # Avoid switching the whole legal share on and off at the reserve
    # threshold. Above the buffer, release extra slots in proportion to
    # excess cover. Reclaim at most one extra project per review unless
    # the ordinary, independently funded public budget already covers it.
    guard = reserve + full_expenses * cfg()["budget"]["emergency_reserve_weeks"]
    previous_plan = old.get("planned_public") if adjacent else None
    if treasury.cash <= guard:
        planned = min(planned, public_points)
    elif valid(previous_plan) or utilization < policy["min_utilization"]:
        room = min(1., (treasury.cash - guard) / max(1, guard))
        planned = min(planned, public_points + room * max(0., legal_capacity - public_points))
        if valid(previous_plan):
            planned = min(planned, max(public_points, previous_plan + speed))

    # A legal allocation is a guarantee, not a limit on private work.
    # When the private queue has actually absorbed idle public points over
    # several months, price only its *additional* work against verified growth.
    multiplier, material_room = 1., 0.
    expansion = peak = cash = 0.
    history = ()
    spec = policy.get("private_expansion")
    if spec and gd:
        multiplier, material_room = _sector_capacity(gd, world, spec)
    if (spec and material_room and not war and world.wars is not None
            and not c.get("conflict") and surplus and min(free, public_flow) > shock):
        history, backlog = _private_backlog(world, old, day, speed, unit, private_limit, policy, spec)
        if len(history) == PAID_WINDOW:
            # Active private work is still evidence for installed capacity
            # when a stock drawdown rules out adding any more this month.
            target = max(target, min(total, public_points + paid_points))
        if backlog:
            from agent.strategy.facts import RUNWAY
            ordinary = min(planned, public_points)
            baseline = max(c["private_construction_used"], total - ordinary)
            recurrent = min(private_flow, contribution) / unit
            liquid = max(0., pool - policy["pool_reserve_weeks"] * max(private_bill, private_flow))
            runway = liquid / (unit * policy["pool_draw_weeks"])
            # Gross purchases rise even when private investment reimburses
            # them. Protect the reserve for these larger bills and one year
            # of the ordinary public draw before buying any short project.
            remainder = max(0., surplus - draw * RUNWAY)
            temporary = min(remainder / RUNWAY, speed * unit * spec["short_project_weeks"])
            reserve_room = (remainder - temporary) / (policy["cash_weeks"] * unit)
            expansion = max(0., min(material_room, total * spec["max_batch_share"], runway, reserve_room,
                                    min(backlog, recurrent) - baseline))
            if expansion:
                planned = ordinary
                private_points = max(private_points, baseline + expansion)
                target = max(target, total + expansion)
                cash = temporary
                peak = min(legal_capacity, planned + min(speed, cash / unit))
    pressure = min(1., max(0., target - total) / max(2 * speed, total * .4))
    staffed, hiring = hiring_levels(gd, world, old.get("staffed", {})) if gd else ({}, {})
    # Covering idle points adds a bill next month; it does not displace
    # existing private work until the unused capacity has been exhausted.
    expected_use = min(total, used + max(0., planned - occupied_public))
    public_used = min(planned, expected_use)
    stocks = dict(day=day, cash=treasury.cash, pool=pool,
                  public_net=public_flow - unit * public_used,
                  private_net=private_flow - unit * (expected_use - public_used))
    return ConstructionFunding(unit, public_flow, private_flow, surplus, draw, public_points,
                               private_points, target, planned, total, utilization, pressure, staffed, hiring,
                               stocks, misses, public_cut, private_cut, shock, payroll_reserve,
                               paid_history, paid_points, refill_expense,
                               expansion, peak, cash, multiplier, history)


def capacity_gain(gd, row, target=None):
    from agent.strategy.materials import frame
    rates = cfg()["construction"]["points_per_level"]
    before = rates.get(frame(gd, row), 2)
    if not target:
        return before
    return max(0, rates.get(target, before) - before) * (row.levels + row.queued)
