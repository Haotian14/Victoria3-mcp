"""Estimate near-term industrial demand including markets that do not exist yet."""
from collections import Counter
from dataclasses import dataclass, field
from math import ceil
from statistics import median

from agent.strategy import administration, economy, materials
from agent.strategy.config import cfg, profile
from agent.strategy.facts import amount


@dataclass(frozen=True)
class Supply:
    need: dict[str, float]
    ready: dict[str, bool]
    queued: Counter
    shortage: dict[str, float]
    starter_states: dict[str, int] = field(default_factory=dict)
    paper_priority: float = 0.


def method_margin(gd, world, state, row, target, wage, previous, policy):
    """Stress the marginal cash flow after switching the entire local industry.

    New output is repriced along with existing sales. Input reductions never
    finance another plant or count as new supply. This only ranks PM changes.
    """
    current = materials.current_method(gd, row, target)
    if (not current or state.isolated or not row.financials_complete
            or not amount(row.employment) or not policy["min_staffing"] <= row.employment <= 1
            or not amount(wage) or wage <= 0):
        return None
    old, new = gd.pms[current], gd.pms[target]
    levels = row.levels + row.queued
    extra_workers = sum(max(0, q - old["employment"].get(role, 0))
                        for role, q in new["employment"].items())
    if extra_workers * levels > state.labor:
        return None
    net_workers = sum(new["employment"].values()) - sum(old["employment"].values())
    margin = -max(0, net_workers) * wage
    purchases = max(0, net_workers) * wage
    for field, revenue in (("outputs", True), ("inputs", False)):
        for good in sorted(old[field].keys() | new[field].keys()):
            delta = new[field].get(good, 0) - old[field].get(good, 0)
            if not delta:
                continue
            market = world.prices.get(good, {})
            price = market.get("price")
            if not amount(price) or price <= 0:
                return None
            if delta < 0:
                # Do not assume that reducing sales will raise the price.
                change = price * delta
            else:
                future = materials.quote(world, good, sales=levels * delta if revenue else 0,
                                         purchases=0 if revenue else levels * delta,
                                         previous=previous, revenue=revenue)
                if not future:
                    return None
                retained = sum(gd.pms.get(pm, {}).get(field, {}).get(good, 0) for pm in row.current_pms)
                change = delta * future + max(0, retained) * (future - price)
            margin += change if revenue else -change
            if not revenue:
                purchases += max(0., change)
    if margin <= purchases * policy["min_margin_fraction"] or row.profit + margin * row.levels * row.employment < 0:
        return None
    return margin


def consumer_viable(gd, world, row, pm):
    """Avoid converting a whole workshop when tools or paper would flood the market."""
    if pm not in ("pm_steel", "pm_sulfite_pulping") or not profile(world).get("subsidies", {}).get("startup"):
        return True
    old = materials.current_method(gd, row, pm)
    if old == pm:
        return True
    if not amount(row.employment) or not 0 <= row.employment <= 1:
        return False
    output, quantity = next(iter(gd.pms[pm]["outputs"].items()))
    market = world.prices.get(output, {})
    buy, sell = market.get("buy"), market.get("sell")
    if not amount(buy) or not amount(sell) or buy <= 0 or sell < 0:
        return False
    current = gd.pms[old]["outputs"].get(output, 0) if old else 0
    gain = quantity * (row.levels + row.queued) - current * row.levels * row.employment
    limit = profile(world).get("trade", {}).get("oversupply_ratio", 1.3)
    return gain <= 0 or sell + gain <= buy * limit


def startup_batch(gd, world, good, buyer, techs, laws, blocked=None):
    """Minimum additional orders for one *whole state*, including queued levels.

    Restrict the check to the chains with a known, single-output buyer.
    Unobserved current PMs can inform a forecast, never authorize a switch.
    """
    methods = cfg()["construction"]["supply_chains"]["upgrades"].get(buyer, ())
    if good not in ("steel", "sulfur"):
        return None
    month = world.date.year * 12 + world.date.month
    batches = []
    for pm in methods:
        target = gd.pms[pm]
        if not target["inputs"].get(good) or not economy.pm_unlocked(gd, pm, techs, laws):
            continue
        for state in world.states:
            row = state.buildings.get(buyer)
            if (not row or not row.levels or state.isolated or not amount(row.employment)
                    or row.employment < .5 or (blocked or {}).get(f"pm:{state.id}:{buyer}", 0) > month):
                continue
            old = materials.current_method(gd, row, pm)
            if old and gd.pms[old]["inputs"].get(good, 0):
                continue
            if not consumer_viable(gd, world, row, pm):
                continue
            batches.append(target["inputs"][good] * (row.levels + row.queued))
    return min(batches, default=0)


def full_supply(gd, world, good, row, techs, laws):
    """Estimate hiring room in a single plant without double-counting its current output."""
    staffing = row.employment
    sell = world.prices.get(good, {}).get("sell")
    if not amount(sell) or sell < 0 or not amount(staffing) or not 0 <= staffing <= 1:
        return None
    group = gd.buildings[row.key]["pmgs"][0]
    methods = [pm for pm in gd.pmgs[group]["pms"] if gd.pms[pm]["outputs"].get(good, 0) > 0
               and economy.pm_unlocked(gd, pm, techs, laws)]
    if not methods:
        return None
    method = materials.current_method(gd, row, methods[0]) or methods[0]
    if method not in methods:
        return None
    return sell + (1 - staffing) * row.levels * gd.pms[method]["outputs"][good]


def _paper_starter(gd, world, techs, laws, ready, queued):
    """If even a fully staffed sulfur mine cannot supply the smallest existing
    conversion, prefer one new mill over expanding an already too large one."""
    policy = profile(world)
    route = policy.get("subsidies", {}).get("startup", {}).get("sulfur")
    if not route or route[0] not in techs:
        return None
    buyer, producer = route[1], cfg()["construction"]["supply_chains"]["producers"]["sulfur"]
    if (not ready.get(buyer) or queued[producer] or queued[buyer] or getattr(world, "wars", ())
            or getattr(world, "threatened", False)):
        return None
    market = world.prices.get("paper", {})
    buy, sell = market.get("buy"), market.get("sell")
    existing = world.prices.get("sulfur", {}).get("buy")
    if not all(amount(n) and n >= 0 for n in (buy, sell, existing)) or buy <= sell:
        return None
    if any((b := s.buildings.get(buyer)) and not s.isolated and
           (b.levels == 1 or any(gd.pms.get(pm, {}).get("inputs", {}).get("sulfur", 0)
                                 for pm in b.current_pms)) for s in world.states):
        return None
    plants = [r for s in world.states if not s.isolated and (r := s.buildings.get(producer)) and r.levels]
    if len(plants) != 1 or not (plants[0].subsidized or plants[0].can_subsidize):
        return None
    batch = startup_batch(gd, world, "sulfur", buyer, techs, laws)
    full = full_supply(gd, world, "sulfur", plants[0], techs, laws)
    if not batch or not full:
        return None
    # A smaller mill under construction or an already viable whole-state
    # switch takes precedence. Never change the actual material limit.
    room = full * policy["industrialization"]["input_buy_sell_limit"] - existing
    method = gd.pms["pm_sulfite_pulping"]
    if not method["inputs"]["sulfur"] <= room < batch or buy - sell < method["outputs"]["paper"]:
        return None
    if materials.risk(world, {"wood": method["inputs"]["wood"]}, {}):
        return None
    choices = [s for s in world.states if s.id >= 0 and s.incorporated and not s.isolated
               and s.labor >= sum(method["employment"].values())
               and amount(s.infrastructure) and amount(s.infrastructure_usage)
               and s.infrastructure > s.infrastructure_usage
               and (b := s.buildings.get(buyer)) and not b.levels and b.can_queue]
    if not choices:
        return None
    return max(choices, key=lambda s: (s.infrastructure - s.infrastructure_usage, s.labor, -s.id)).id


def _mill_margin(gd, world, state, row, techs, laws, previous, reserved):
    """One new paper level, after repricing its output, inputs and local wages."""
    if (not row or not row.can_queue or row.queued or row.subsidized or state.isolated
            or not state.incorporated or state.id < 0 or state.famine
            or not amount(state.infrastructure) or not amount(state.infrastructure_usage)
            or state.infrastructure <= state.infrastructure_usage):
        return None
    groups = gd.buildings[row.key]["pmgs"]
    base = gd.pmgs[groups[0]]["pms"][0]
    method = materials.current_method(gd, row, base) if row.levels else base
    if not method or not economy.pm_unlocked(gd, method, techs, laws):
        return None
    if row.levels and (not row.financials_complete or row.profit < 0 or not amount(row.employment)
                       or row.employment < profile(world)["industrialization"]["administration_upgrade"]["min_mill_employment"]):
        return None
    # A fresh mill is priced at the basic press. For an existing mill include
    # the actual automation inputs as well, retaining a full workforce quote.
    inputs = Counter(gd.pms[method]["inputs"])
    for pm in row.current_pms:
        if pm != method and pm in gd.pms:
            inputs.update(gd.pms[pm]["inputs"])
    people = sum(gd.pms[method]["employment"].values())
    if state.labor < people or materials.risk(world, inputs, reserved):
        return None
    wages = [b.wage_rate for k, b in state.buildings.items()
             if b.levels and "subsistence" not in k and amount(b.wage_rate) and b.wage_rate > 0]
    if not wages:
        return None
    wage = max(row.wage_rate or 0, median(wages)) * people * cfg()["construction"]["wage_mix"] / 10000
    if row.levels:
        wage = max(wage, row.wages_expense / (row.levels * row.employment))

    def after(good, quantity, output=False):
        market = world.prices.get(good, {})
        buy, sell, base, price = (market.get(k) for k in ("buy", "sell", "base", "price"))
        prior = previous.get(good, {}).get("price", price)
        if not all(amount(v) and v > 0 for v in (buy, sell, base, price, prior)):
            return None
        if output:
            sell += quantity
        else:
            buy += quantity + reserved.get(good, 0)
        imbalance = max(-1., min(1., (buy - sell) / min(buy, sell)))
        projected = base * (1 + administration.PRICE_RANGE * imbalance)
        return (min if output else max)(price, prior, projected)

    quantity = gd.pms[method]["outputs"]["paper"]
    price = after("paper", quantity, True)
    if not price:
        return None
    margin = price * quantity - wage
    for good, q in inputs.items():
        quote = after(good, q)
        if not quote:
            return None
        margin -= q * quote
    return margin if margin > 0 else None


def _reform_paper(gd, world, techs, laws, facts, supply, idle_output):
    """Target enough sell orders for the next affordable horizontal office batch."""
    key = administration.PAPER_MILL
    policy = profile(world).get("industrialization", {}).get("administration_upgrade", {})
    available = world.country.get("bureaucracy")
    if (not policy or not facts.reform_target or not amount(available) or facts.pending_bureaucracy is None
            or facts.treasury.emergency or not supply.ready.get(key) or supply.queued[key]
            or getattr(world, "wars", ()) or getattr(world, "threatened", False)):
        return None
    pending = administration.pipeline(gd, world)
    gap = facts.reform_target + facts.pending_bureaucracy - available - pending.bureaucracy
    if gap <= 0 or not administration.paper_market(world, facts):
        return None
    office = "pm_horizontal_drawer_cabinets"
    if not economy.pm_unlocked(gd, office, techs, laws):
        return None
    levels = min(ceil(gap / cfg()["production"]["administration"][office]), policy["paper_planning_levels"])
    additional = levels * gd.pms[office]["inputs"]["paper"]
    paper = world.prices["paper"]
    # Invert the same price curve as the upgrade policy. The extra demand
    # belongs on top of orders already on the market, not in place of them.
    ratio = 1 + (policy["paper_ratio"] - 1) / administration.PRICE_RANGE
    required = (paper["buy"] + pending.paper + additional) / ratio
    missing = required - paper["sell"] - idle_output
    if missing <= 0:
        return None
    reserved = materials.outstanding(gd, world, facts.funding.hiring if facts.funding else {},
                                     multiplier=facts.funding.capacity_multiplier if facts.funding else 1.)
    choices = []
    for state in world.states:
        if state.id != supply.starter_states.get(key, state.id):
            continue
        margin = _mill_margin(gd, world, state, state.buildings.get(key), techs, laws,
                              facts.previous_prices or {}, reserved)
        if margin:
            choices.append((margin, -state.id))
    if not choices:
        return None
    urgency = min(1., missing / max(1., paper["sell"] * policy["max_batch_share"]))
    return -max(choices)[1], policy["paper_priority"] * (.8 + .2 * urgency)


def forecast(gd, world, techs, laws, facts):
    """Price a first operating cluster, not a country-wide switch to the latest method.

    A new method is optional. Its inputs inform upstream construction but cannot
    authorize the switch. Actual sell orders still have to pass the material ledger.
    """
    spec = cfg()["construction"]["supply_chains"]
    producers = spec["producers"]
    prices = world.prices
    built, queued, output, idle = Counter(), Counter(), Counter(), Counter()
    for s in world.states:
        for k, b in s.buildings.items():
            built[k] += b.levels
            queued[k] += b.queued
            if amount(b.employment) and b.levels:
                idle[k] += b.levels * max(0, min(1, 1 - b.employment))
    capacity = max(1, int(facts.government_capacity // 65))
    batch = min(capacity, spec["max_cluster"])
    demand = Counter()
    def ask(method, levels):
        if levels and economy.pm_unlocked(gd, method, techs, laws):
            for g, q in gd.pms[method]["inputs"].items():
                if g in producers and q > 0:
                    demand[g] = max(demand[g], q * min(batch, levels))
    for key, methods in spec["upgrades"].items():
        for method in methods:
            ask(method, built[key] + queued[key])

    paper_gap = max(0, facts.bureaucracy_target - (world.country.get("bureaucracy") or 0))
    if paper_gap and built["building_government_administration"]:
        # Build paper before converting a batch of cabinets.
        demand["paper"] = max(demand["paper"], min(200, paper_gap / 3))
    if "railways" in techs and any(s.incorporated and (s.infrastructure or 0) - (s.infrastructure_usage or 0)
                                   < 10 for s in world.states):
        ask("pm_early_trains", 1)
    if "line_infantry" in techs and world.country.get("army_size"):
        demand["small_arms"] = min(70, world.country["army_size"] * .20)
    rank = (world.country.get("rank_name") or "").lower()
    recruiting = profile(world).get("military_recruitment", {})
    eligible = not recruiting.get("peace_requires_recognized") or (
        rank and "未受认可" not in rank and "unrecognized" not in rank)
    if "artillery" in techs and world.country.get("army_size") and eligible:
        demand["artillery"] = min(20, world.country["army_size"] * .05)
    if "general_staff" in techs and world.country.get("army_size"):
        demand["ammunition"] = min(45, world.country["army_size"] * .1)

    # Use the simplest feasible method to bootstrap a chain. For example,
    # a tool workshop can still make crude tools while waiting for iron.
    ready = {}
    methods = {}
    for good, key in producers.items():
        building = gd.buildings[key]
        candidates = [gd.pms[pm] for pm in gd.pmgs[building["pmgs"][0]]["pms"]
                      if economy.pm_unlocked(gd, pm, techs, laws) and gd.pms[pm]["outputs"].get(good, 0) > 0]
        if not candidates or not set(building["techs"]) <= techs:
            continue
        base = candidates[0]
        methods[good] = base
        ready[key] = all((prices.get(g, {}).get("sell") or 0) > 0 for g, q in base["inputs"].items() if q > 0)
        unit = base["outputs"][good]
        output[good] = (queued[key] + .75 * idle[key]) * unit
        # Output is a flow. A tiny sale from a mostly empty plant is not a
        # signal to duplicate that plant in a different province every month.
        if idle[key] >= max(.6, .35 * built[key]) and (
                prices.get(good, {}).get("buy") or 0) <= (prices.get(good, {}).get("sell") or 0) + output[good]:
            ready[key] = False
    # Follow missing links upstream only. Do not fund both an idle downstream
    # plant and its prerequisite before either can hire.
    for _ in range(len(methods)):
        changed = False
        for good, base in methods.items():
            if not demand[good] and not prices.get(good, {}).get("buy"):
                continue
            if ready[producers[good]]:
                continue
            for g, q in base["inputs"].items():
                if g in producers and demand[g] < q and not prices.get(g, {}).get("sell"):
                    demand[g] = q
                    changed = True
        if not changed:
            break
    need, shortage = {}, {}
    for good, key in producers.items():
        buy, sell = (prices.get(good, {}).get(k) for k in ("buy", "sell"))
        if not (amount(buy) and amount(sell)) or key not in ready:
            continue
        # For thin markets seed one plant only. Empty staffed capacity must
        # hire or become profitable before we duplicate it.
        if not sell and (built[key] or queued[key]):
            ready[key] = False
        supply = sell + output[good]
        target = max(buy, demand[good])
        if not target or not ready.get(key):
            continue
        deficit = max(0, target - supply)
        if deficit:
            need[key] = min(1., deficit / target)
        shortage[good] = max(0, (buy - supply) / max(1, buy))
    starter_states = {}
    starter = _paper_starter(gd, world, techs, laws, ready, queued)
    if starter is not None:
        need["building_paper_mill"] = 1.
        starter_states["building_paper_mill"] = starter
    supply = Supply(need, ready, queued, shortage, starter_states)
    paper = _reform_paper(gd, world, techs, laws, facts, supply, output["paper"])
    if paper:
        state, priority = paper
        starter_states[administration.PAPER_MILL] = state
        return Supply(need, ready, queued, shortage, starter_states, priority)
    return supply


def public_output(row, group):
    rates = cfg()["production"][group]
    return next((rates[pm] for pm in row.current_pms if pm in rates), None)


def public_queue(world, key, group, fallback):
    return sum(row.queued * (public_output(row, group) or fallback)
               for s in world.states if (row := s.buildings.get(key)) and row.queued)
