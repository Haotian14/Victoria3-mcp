"""Price new government obligations against occupied offices and actual paper sales."""

from dataclasses import dataclass

from agent.strategy import growth, materials, project_costs
from agent.strategy.config import Decision, cfg, profile
from agent.strategy.facts import amount, government_capacity

ADMIN = "building_government_administration"
UNIVERSITY = "building_university"
PAPER_MILL = "building_paper_mill"
PRICE_RANGE = .75


@dataclass(frozen=True)
class Pipeline:
    bureaucracy: float = 0
    paper: float = 0
    existing: float = 0
    payroll: float = 0
    hiring_paper: float = 0
    complete: bool = True


def pipeline(gd, world):
    """Vacancies and queued levels hold a slot, but never create tax income."""
    rates = cfg()["production"]["administration"]
    bureaucracy = paper = existing = payroll = hiring_paper = 0.
    complete = True
    for state in world.states:
        for key in (ADMIN, UNIVERSITY):
            row = state.buildings.get(key)
            if not row or not (row.levels or row.queued):
                continue
            group = gd.buildings[key]["pmgs"][0]
            options = gd.pmgs[group]["pms"]
            active = next((pm for pm in row.current_pms if pm in options), None)
            if not active or not amount(row.employment) or not 0 <= row.employment <= 1:
                complete = False
            employed = row.employment if amount(row.employment) and 0 <= row.employment <= 1 else 0
            occupied = row.levels * employed
            pending = row.queued + row.levels - occupied
            consumption = max(gd.pms[pm]["inputs"].get("paper", 0) for pm in ([active] if active else options))
            existing += occupied * consumption
            paper += pending * consumption
            if key == ADMIN:
                # An isolated or persistently idle office cannot cure a
                # national deficit merely by having unfilled positions.
                hiring = 0.
                if not state.isolated and state.incorporated and employed >= .8:
                    workers = sum(sum(gd.pms[pm]["employment"].values()) for pm in row.current_pms if pm in gd.pms)
                    if workers > 0:
                        hiring = min(row.levels - occupied, max(0, state.labor) / workers)
                bureaucracy += (row.queued + hiring) * rates.get(active, max(rates.values()))
            # The queue ledger separately prices payroll on new levels.
            if row.levels and employed < 1:
                hiring_paper += consumption * (row.levels - occupied)
                if (not employed or not row.financials_complete or not amount(row.wages_expense)
                        or row.wages_expense <= 0):
                    complete = False
                else:
                    payroll += row.wages_expense * (1 - employed) / employed
    return Pipeline(bureaucracy, paper, existing, payroll, hiring_paper, complete)


def paper_market(world, facts):
    """Stress with the less favorable of the last two observed markets."""
    now = world.prices.get("paper", {})
    previous = (facts.previous_prices or {}).get("paper", now)
    price, base, buy, sell = (now.get(k) for k in ("price", "base", "buy", "sell"))
    prior, demand, supply = (previous.get(k) for k in ("price", "buy", "sell"))
    if (not all(amount(n) and n > 0 for n in (price, base, sell, prior, supply))
            or not all(amount(n) and n >= 0 for n in (buy, demand))):
        return None
    return max(price, prior), base, max(buy, demand), min(sell, supply)


def paper_room(gd, world, facts):
    """Safe additional weekly paper orders, after public construction and hiring."""
    industrial = profile(world).get("industrialization", {})
    policy = industrial.get("administration_upgrade")
    market = paper_market(world, facts)
    pending = pipeline(gd, world)
    if not market or not policy or not pending.complete:
        return 0.
    price, base, buy, sell = market
    if price > base * policy["paper_ratio"]:
        return 0.
    ratio = min(industrial["input_buy_sell_limit"], 1 + (policy["paper_ratio"] - 1) / PRICE_RANGE)
    return max(0., min(sell * policy["max_batch_share"], sell * ratio - buy) - pending.paper)


def service_surplus(world, facts):
    """Recurring headroom for optional service expansion, never cash or pool draw."""
    c = world.country
    if (world.wars != () or world.threatened or c.get("conflict") or facts.treasury.emergency
            or any(s.famine for s in world.states) or not amount(facts.tax_waste)
            or not 0 <= facts.tax_waste <= profile(world)["institution_gate"]["max_tax_waste"]
            or not amount(facts.pending_bureaucracy) or facts.pending_bureaucracy
            or not amount(c.get("bureaucracy")) or not amount(c.get("institutions"))
            or world.institution_details is None or (c["institutions"] and not world.institution_details)):
        return 0.
    if any(r.changing is not False or r.level is None or r.target not in (0, r.level)
           for r in world.institution_details.values()):
        return 0.
    if not all(amount(c.get(key)) and c[key] >= 0 for key in
               ("income", "investment_income", "construction_goods", "government_construction_goods")):
        return 0.
    if c["income"] <= c["investment_income"]:
        return 0.
    settled = growth.net_bill(c)
    bill = max(c["government_construction_goods"], settled)
    flow = facts.treasury.balance - facts.pending_weekly - (bill - settled)
    if facts.funding:
        if facts.funding.payroll_shock_weekly:
            return 0.
        flow = min(flow, facts.funding.public_flow - bill)
    return max(0., flow)


def reform_budget(gd, world, facts, pending, policy):
    """Spend only recurring surplus, after committed work at historical unit cost.

    The public capacity target includes optional future jobs and stock draw.
    Neither unused slots nor projected tax recoveries belong to the cash bill.
    """
    funding, c = facts.funding, world.country
    market = paper_market(world, facts)
    if (not pending.complete or not funding or not market or not (facts.previous_prices or {}).get("paper")
            or getattr(world, "wars", None) != () or world.threatened or facts.pending_bureaucracy is None
            or facts.treasury.emergency or funding.payroll_shock_weekly):
        return 0.
    if not all(amount(c.get(k)) and c[k] >= 0 for k in (
            "income", "investment_income", "construction_goods", "government_construction_goods",
            "government_construction_used", "queue_government")):
        return 0.
    queue = world.government_queue
    if queue is None or len(queue) < c["queue_government"]:
        return 0.
    upkeep = pending.payroll + pending.hiring_paper * market[0]
    for job in queue:
        state_id = job.get("state_id")
        if not world.state(state_id) or job.get("under_construction") is None:
            return 0.
        quote = project_costs.estimate(gd, world, Decision("build", dict(
            state=state_id, building=job.get("building"))), world.researched, world.costs)
        if quote.operating_weekly is None:
            return 0.
        upkeep += quote.operating_weekly
    points = max(c["government_construction_used"],
                 min(government_capacity(c), len(queue) * facts.project_speed))
    for state in world.states:
        filling = funding.hiring.get(str(state.id), 0)
        if filling:
            points += filling * growth.capacity_gain(gd, state.buildings[materials.SECTOR])
    settled = growth.net_bill(c)
    pressure = max(settled, c["government_construction_goods"], points * funding.unit)
    direct = facts.treasury.balance - facts.pending_weekly - (pressure - settled)
    smooth = funding.public_flow - pressure
    flow = min(direct, smooth) - upkeep
    domestic = c["income"] - c["investment_income"]
    cap = max(0., min(flow * policy["surplus_share"], domestic * policy["reform_income_share"]))
    return cap if facts.treasury.covers(cap + upkeep + facts.pending_weekly + pressure - settled) else 0.


def tax_recovery(state, row, before, after, policy):
    """An affordability *test* for voluntary reforms. Never credit this estimate."""
    capacity, usage = state.tax_capacity, state.tax_capacity_usage
    lost, collected = state.uncollected_tax_amount, state.taxation_revenue
    if not all(amount(n) and n > 0 for n in (capacity, usage, lost, collected)) or usage <= capacity:
        return 0.
    gap = usage - capacity
    free = max(0., gap - before * (row.queued + row.levels * (1 - row.employment)))
    gain = (after - before) * row.levels * row.employment
    yield_per_point = min(lost / gap, collected / capacity)
    return min(free, gain) * yield_per_point * policy["tax_realization"]
