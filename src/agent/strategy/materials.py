"""Price full-state method changes and upcoming construction-sector inputs."""
from collections import Counter

from agent.strategy.config import cfg, profile
from agent.strategy.facts import amount

SECTOR = "building_construction_sector"


def current_method(gd, row, target):
    """Find the old method in the same group, never net unrelated groups."""
    for group in gd.buildings[row.key]["pmgs"]:
        methods = gd.pmgs[group]["pms"]
        if target in methods:
            known = [pm for pm in row.current_pms if pm in methods]
            return known[0] if len(known) == 1 else None
    return None


def frame(gd, row):
    methods = gd.pmgs[gd.buildings[SECTOR]["pmgs"][0]]["pms"]
    return next((pm for pm in row.current_pms if pm in methods), methods[0])


def extra_inputs(gd, row, target, *, multiplier=1.):
    old = current_method(gd, row, target)
    before = gd.pms[old]["inputs"] if old else {}
    # Upgrades affect every level in this state. Count queued levels too,
    # and never fund a second conversion with an expected saving.
    scale = multiplier if row.key == SECTOR else 1.
    return {g: (q - before.get(g, 0)) * (row.levels + row.queued) * scale
            for g, q in gd.pms[target]["inputs"].items() if q > before.get(g, 0)}


def outstanding(gd, world, hiring=None, *, multiplier=1.):
    result = Counter()
    for state in world.states:
        row = state.buildings.get(SECTOR)
        levels = row.queued + (hiring or {}).get(str(state.id), 0) if row else 0
        if levels:
            for good, quantity in gd.pms[frame(gd, row)]["inputs"].items():
                result[good] += levels * quantity * multiplier
        fort = state.buildings.get("building_naval_fortification")
        if fort and fort.queued:
            for good, quantity in gd.pms["pm_naval_fortification_basic"]["inputs"].items():
                result[good] += fort.queued * quantity
    return result


def quote(world, good, *, purchases=0., sales=0., previous=None, revenue=False):
    """Stress a whole-state change against current, previous and post-order prices."""
    row = world.prices.get(good, {})
    buy, sell, price, base = (row.get(k) for k in ("buy", "sell", "price", "base"))
    prior = (previous or {}).get(good, {}).get("price", price)
    if (not all(amount(v) and v > 0 for v in (price, base, prior, sell))
            or not amount(buy) or buy < 0):
        return None
    buy += purchases
    sell += sales
    imbalance = (buy - sell) / min(buy, sell) if buy else -1.
    projected = base * (1 + .75 * max(-1., min(1., imbalance)))
    return (min if revenue else max)(price, prior, projected)


def frame_prices(gd, world, row, target, added, reserved, previous):
    """Material cost per operating point, before and after a whole-state switch."""
    rates = cfg()["construction"]["points_per_level"]
    before = current_method(gd, row, target)
    if before not in rates or target not in rates:
        return None
    prices = []
    for pm in (before, target):
        cost = 0.
        for good, quantity in gd.pms[pm]["inputs"].items():
            price = quote(world, good, purchases=added.get(good, 0) + reserved.get(good, 0),
                          previous=previous, revenue=pm == before)
            if not price:
                return None
            cost += quantity * price
        prices.append(cost / rates[pm])
    return tuple(prices)


def frame_staffed(gd, state, row, old, target, policy):
    """Account for the new occupations, even if total headcount is unchanged."""
    if not amount(row.employment) or not policy["min_staffing"] <= row.employment <= 1:
        return False
    now = gd.pms[old]["employment"]
    future = gd.pms[target]["employment"]
    vacancies = sum(max(0, count - now.get(role, 0) * row.employment) * row.levels
                    for role, count in future.items())
    return state.labor >= vacancies + sum(future.values()) * row.queued


def throughput_gain(gd, world, facts, fraction):
    """Additional staffed points only if present orders can absorb the inputs."""
    rates = cfg()["construction"]["points_per_level"]
    additions = Counter()
    points = 0.
    for state in world.states:
        row = state.buildings.get(SECTOR)
        if not row or not row.levels:
            continue
        method = current_method(gd, row, next(iter(rates)))
        if not method or not amount(row.employment) or not 0 <= row.employment <= 1:
            return 0.
        points += row.levels * row.employment * fraction * rates[method]
        for good, quantity in gd.pms[method]["inputs"].items():
            additions[good] += quantity * fraction * (row.levels + row.queued)
    f = facts.funding
    pending = outstanding(gd, world, f.hiring, multiplier=f.capacity_multiplier) if f else {}
    return 0. if risk(world, additions, pending, conversion=True) else points


def risk(world, added, reserved, *, conversion=False):
    """Bound order pressure even on the very first large state conversion."""
    policy = profile(world).get("industrialization")
    if not policy:
        return ""
    limit = policy["frame_buy_sell_limit" if conversion else "input_buy_sell_limit"]
    for good, quantity in added.items():
        if quantity <= 0:
            continue
        market = world.prices.get(good, {})
        buy, sell = market.get("buy"), market.get("sell")
        if not amount(buy) or buy < 0 or not amount(sell) or sell <= 0:
            return f"{good} 订单不完整或无供给"
        increase = reserved.get(good, 0) + quantity
        if conversion and increase > sell * policy["frame_supply_share"]:
            return f"{good} 新增需求 {increase:g} 超过本批供给余量"
        if buy + increase > sell * limit:
            return f"{good} 预计买卖比 {(buy + increase) / sell:.2f} 超过 {limit:.2f}"
    return ""


def frame_bottlenecks(gd, world, techs, laws, hiring=None, *, multiplier=1.):
    """Additional sell orders needed for the next whole-state upgrade.

    A market can have no current shortage and still be too thin for one
    state. Solve the same two constraints used by risk() for sell orders.
    Count queued suppliers conservatively before committing another plant.
    """
    from agent.strategy import economy
    policy = profile(world).get("industrialization")
    if not policy:
        return {}
    spec = cfg()["construction"]
    producers = spec["supply_chains"]["producers"]
    frames = gd.pmgs[gd.buildings[SECTOR]["pmgs"][0]]["pms"]
    pending = outstanding(gd, world, hiring, multiplier=multiplier)
    result = {}
    transition = policy.get("frame_transition")
    for kind in ("iron", "steel"):
        target = spec["construction_pm"][kind]
        if not economy.pm_unlocked(gd, target, techs, laws):
            continue
        scope = [row for s in world.states if not s.isolated and (row := s.buildings.get(SECTOR))
                 and row.levels and (old := current_method(gd, row, target))
                 and frames.index(old) < frames.index(target)
                 and (not transition or frame_staffed(gd, s, row, old, target, transition))]
        if not scope:
            continue
        next_state = min(scope, key=lambda r: r.levels + r.queued)
        for good, q in extra_inputs(gd, next_state, target, multiplier=multiplier).items():
            market = world.prices.get(good, {})
            buy, sell = market.get("buy"), market.get("sell")
            if good not in producers or not amount(buy) or not amount(sell):
                continue
            marginal = q + pending[good]
            floor = max(marginal / policy["frame_supply_share"],
                        (buy + marginal) / policy["frame_buy_sell_limit"])
            key = producers[good]
            method = gd.pmgs[gd.buildings[key]["pmgs"][0]]["pms"][0]
            capacity = max(1, gd.pms[method]["outputs"].get(good, 0))
            queued = sum(b.queued for s in world.states if (b := s.buildings.get(key)))
            deficit = floor - sell - capacity * queued * .8
            if deficit > 0:
                result[good] = max(result.get(good, 0), deficit)
    return result
