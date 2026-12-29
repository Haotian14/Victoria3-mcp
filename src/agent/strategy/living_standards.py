"""Rank one affordable response to persistent household shortages."""
from collections import Counter
from dataclasses import replace

from agent.strategy import materials
from agent.strategy.config import cfg, profile
from agent.strategy.facts import amount


FOOD = ("grain", "fish", "fruit", "meat", "groceries")
CLOTHING = ("clothes", "fabric")
PRODUCTS = {
    "building_rice_farm": "grain", "building_wheat_farm": "grain",
    "building_maize_farm": "grain", "building_millet_farm": "grain", "building_rye_farm": "grain",
    "building_fishing_wharf": "fish", "building_banana_plantation": "fruit",
    "building_livestock_ranch": "meat", "building_food_industry": "groceries",
    "building_textile_mill": "clothes",
}


def _market(row):
    return (all(amount(row.get(k)) and row[k] > 0 for k in ("base", "price"))
            and all(amount(row.get(k)) and row[k] >= 0 for k in ("buy", "sell")))


def protects_staples(gd, world, facts, row, target):
    """Do not use up the grain reserve or cut scarce household output for profit."""
    old = materials.current_method(gd, row, target)
    if not old:
        return True
    before, after = gd.pms[old], gd.pms[target]
    if facts.distress and any(q > after["outputs"].get(good, 0) and facts.shortages.get(good, 0) > .1
                              for good, q in before["outputs"].items() if good in FOOD + CLOTHING + ("wood",)):
        return True
    grain = materials.extra_inputs(gd, row, target).get("grain", 0)
    if not grain:
        return False
    order = world.prices.get("grain", {})
    cover = profile(world).get("living_standards", {}).get("grain_cover", 1.)
    return not _market(order) or (order["buy"] + grain) * cover > order["sell"] - facts.grain_at_risk


def _recipe(gd, row):
    """Use actual methods when observed, otherwise just the basic process.

    Optional canneries, orchards and luxury production must not inflate the
    apparent return of a new building before a method has been selected.
    """
    base = gd.pmgs[gd.buildings[row.key]["pmgs"][0]]["pms"]
    methods = row.current_pms if set(base).intersection(row.current_pms) else (base[0],)
    outputs, inputs, workers = Counter(), Counter(), 0
    for pm in methods:
        data = gd.pms.get(pm, {})
        outputs.update(data.get("outputs", {}))
        inputs.update(data.get("inputs", {}))
        workers += sum(data.get("employment", {}).values())
    return +outputs, +inputs, workers


def _gaps(world, previous, pending, policy):
    """Value missing orders at base prices, capped by observed excess cost.

    Use the smaller signal from two consecutive months. Surpluses of
    substitutes offset the gap. Fabric can cover at most half of simple
    clothing needs, unlike finished clothing.
    """
    result = {}
    for group in (FOOD, CLOTHING):
        lost, spare, demand = {}, 0., 0.
        if any(not _market(world.prices.get(g, {})) or not _market(previous.get(g, {})) for g in group):
            continue
        for good in group:
            now, old = world.prices.get(good, {}), previous.get(good, {})
            base = now["base"]
            gap = now["buy"] - now["sell"] - pending[good]
            demand += now["buy"] * base
            spare += max(0, -gap) * base * (.5 if good == "fabric" else 1.)
            value = min(gap * base, (old["buy"] - old["sell"]) * old["base"],
                        (now["price"] - base) * now["buy"], (old["price"] - old["base"]) * old["buy"])
            if value > 0:
                lost[good] = value
        pressure = (sum(lost.values()) - spare) / max(1, demand)
        if pressure >= policy["min_basket_gap"]:
            for good, value in lost.items():
                result[good] = (pressure, value / demand, value)
    return result


def _ceiling(world, facts, candidates, policy):
    """Keep the first project for each unserved critical need ahead of the bonus."""
    urgent = set()
    if (world.country.get("bureaucracy") or 0) < 0:
        urgent.add("building_government_administration")
    for good, producer in cfg()["construction"]["supply_chains"]["producers"].items():
        market = world.prices.get(good, {})
        if _market(market) and market["buy"] > market["sell"] * policy["max_input_ratio"]:
            urgent.add(producer)
    active = {r.get("building") for r in world.government_queue}
    first = Counter()
    for item in candidates:
        key, goal = item.args["building"], item.args.get("goal", "")
        if key in active:
            continue
        reform = facts.reform_target > 0 and goal in ("改革行政", "改革供纸")
        critical = key in urgent or goal.startswith("框架备料") or goal == "补齐工业投入"
        # Do not grant veto power to a low-value producer merely because
        # it is in a reform supply chain or has a small local shortage.
        if reform or (critical and item.score >= policy["max_priority"] * .65):
            first[key] = max(first[key], item.score)
    return min([policy["max_priority"]] + [score - .01 for score in first.values()])


def prioritize(gd, world, facts, candidates, wages, national, costs):
    """Conserve scarce grain and rank one project for the ordinary ledger."""
    policy = profile(world)["living_standards"]
    grain = world.prices.get("grain", {})
    prior = (facts.previous_prices or {}).get("grain", {})
    if (_market(grain) and grain["buy"] > grain["sell"] - facts.grain_at_risk
            and (facts.grain_at_risk or (_market(prior) and prior["buy"] > prior["sell"]))):
        # All bakery methods consume grain. Protect the staple even when
        # ordinary industrial profit would favor another food factory.
        candidates = [d for d in candidates if d.args["building"] != "building_food_industry"]
    waste = facts.tax_waste if facts.tax_waste is not None else world.country.get("tax_waste")
    # The collected-tax ratio includes losses that persist even at a positive
    # bureaucracy balance. Do not wait indefinitely for 2% when administration
    # already covers both existing and pending institutions.
    available = world.country.get("bureaucracy")
    limit = policy["max_tax_waste"]
    if (amount(available) and amount(facts.pending_bureaucracy) and available >= facts.pending_bureaucracy
            and facts.treasury.balance > facts.pending_weekly):
        limit = policy.get("funded_tax_waste", limit)
    if (not facts.distress or not facts.previous_prices or facts.grain_at_risk or not wages
            or facts.government_capacity < policy["min_public_slots"] * facts.project_speed
            or world.government_queue is None or any(s.famine for s in world.states)
            or any(r.get("building") in PRODUCTS for r in world.government_queue)
            or (waste or 0) > limit):
        return candidates

    pending, waiting = Counter(), Counter()
    inputs = materials.outstanding(gd, world, facts.funding.hiring if facts.funding else None,
                                   multiplier=facts.funding.capacity_multiplier if facts.funding else 1.)
    for state in world.states:
        for key in PRODUCTS:
            row = state.buildings.get(key)
            if not row or state.isolated:
                continue
            vacant = row.levels * (1 - row.employment) if amount(row.employment) else 0
            levels = row.queued + max(0, vacant)
            if levels:
                # Building queues include privately funded extensions.
                output, used, _ = _recipe(gd, row)
                waiting[key] += levels
                for g, q in output.items():
                    pending[g] += q * levels
                for g, q in used.items():
                    inputs[g] += q * levels
    gaps = _gaps(world, facts.previous_prices, pending, policy)
    if not gaps:
        return candidates

    ceiling = _ceiling(world, facts, candidates, policy)
    best = None
    for i, d in enumerate(candidates):
        key = d.args["building"]
        good = PRODUCTS.get(key)
        if good not in gaps:
            continue
        state = world.state(d.args["state"])
        row = state.buildings[key]
        if (not state.incorporated or state.isolated or not amount(state.infrastructure)
                or not amount(state.infrastructure_usage) or state.infrastructure <= state.infrastructure_usage
                or row.queued or row.subsidized or (row.levels and (
                    not amount(row.employment) or row.employment < policy["min_employment"]
                    or not row.financials_complete or row.profit < 0))):
            continue
        output, used, workers = _recipe(gd, row)
        if not output[good] or not 0 < workers <= state.labor:
            continue
        if gd.buildings[key]["group"] in ("bg_staple_crops", "bg_ranching", "bg_plantations"):
            rice = state.buildings.get("building_subsistence_rice_farm")
            if rice and rice.levels and (rice.employed or 0) > workers * rice.levels:
                continue
        if any(not _market(world.prices.get(g, {})) for g in output.keys() | used.keys()):
            continue
        if any((world.prices[g]["buy"] + inputs[g] + q) >
               world.prices[g]["sell"] * (1 / policy["grain_cover"] if g == "grain"
                                          else policy["max_input_ratio"]) for g, q in used.items()):
            continue
        # Stress the margin against a price retreat. Do not count projected
        # profits as public income, nor fund a project on a price spike.
        wage = row.wage_rate or wages.get(state.id, national)
        revenue = sum(q * min(world.prices[g]["price"], 1.15 * world.prices[g]["base"])
                      for g, q in output.items())
        bill = sum(q * world.prices[g]["price"] for g, q in used.items())
        if (not amount(wage) or wage <= 0 or
                revenue <= bill + workers * wage * cfg()["construction"]["wage_mix"] / 10000):
            continue
        pressure, share, value = gaps[good]
        delivery = output[good] * world.prices[good]["base"]
        if value < 2 * delivery:
            continue
        points = costs.get(key) or gd.buildings[key].get("construction")
        if not points:
            continue
        # Give a small market with cheap substitutes less weight than an
        # expensive shortage that a single additional plant cannot cover.
        if good in FOOD:
            delivery -= sum(q * world.prices[g]["base"] for g, q in used.items() if g in FOOD)
            if delivery <= 0:
                continue
        score = policy["max_priority"] * (.42 + .22 * min(1, pressure / .20)
                                         + .16 * min(1, share / .08) + .20 * min(1, delivery / (3 * points)))
        score /= 1 + .35 * waiting[key]
        if min(ceiling, score) > d.score and (best is None or score > best[0]):
            best = score, i, state.name, good, value
    if best is not None:
        score, index, name, good, value = best
        score = min(ceiling, score)
        item = candidates[index]
        candidates = list(candidates)
        candidates[index] = replace(item, score=score, args={**item.args, "goal": "民生保供 " + good},
                                    why=f"民生保供 {good} · {name} · 连续两月缺货，缺口估值约 {value:,.0f}/周，效用 {score:.1f}")
    return candidates
