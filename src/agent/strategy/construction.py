"""Rank marginal supply, public services and expansion in comparable utility units."""
from dataclasses import replace
from statistics import median
from math import sqrt

from agent.observe import WorldSnapshot
from agent.strategy.facts import ESSENTIALS, MATERIALS, amount, derive
from agent.gamedata import GameData
from agent.observe import Snapshot
from agent.strategy import economy, industry as industrial_supply, living_standards, materials
from agent.strategy.config import Decision, cfg, profile

SECTOR = "building_construction_sector"
ADMIN = "building_government_administration"
UNIVERSITY = "building_university"
FINANCIAL = "building_financial_district"
RAILWAY = "building_railway"
FORT = "building_naval_fortification"
PORT = "building_port"
TRADE_CENTER = "building_trade_center"
LOGGING = "building_logging_camp"
MINE = "building_iron_mine"
TOOLS = "building_tooling_workshop"


def expansion_site(gd, state, method, spec):
    """Verify one new level against the observed plant, labor and transport."""
    row = state.buildings.get(SECTOR)
    if (not row or not row.can_queue or not row.levels or row.queued or row.subsidized
            or not state.incorporated or state.isolated or not row.financials_complete
            or not amount(row.employment) or not spec["min_staffing"] <= row.employment <= 1
            or not amount(row.wages_expense) or row.wages_expense <= 0
            or not amount(row.wage_rate) or row.wage_rate <= 0
            or not amount(state.infrastructure) or not amount(state.infrastructure_usage)
            or state.infrastructure - state.infrastructure_usage < 2):  # bg_construction, 1.15.3
        return False
    workers = sum(gd.pms[method]["employment"].values())
    return workers > 0 and state.labor >= max(1500, workers * (1 + row.levels * (1 - row.employment)))


def _industry_location(state, key, cluster):
    """Value local supply, room to grow and actual workers, not state ID."""
    def levels(building):
        row = state.buildings.get(building)
        return row.levels if row else 0
    margin = (state.infrastructure or 0) - (state.infrastructure_usage or 0)
    score = 1 + .08 * min(1, max(0, margin) / 35)
    if margin < 4:
        score *= .6
    if key in (SECTOR, MINE, TOOLS, LOGGING):
        for other, cap in ((LOGGING, 6), (MINE, 3), (TOOLS, 2), (SECTOR, 3)):
            if other != key:
                score += .13 * min(1, levels(other) / cap)
        if key == SECTOR:
            # Keep early conversions small. Frame methods affect the entire
            # state, so a single giant hub cannot be upgraded incrementally.
            score /= 1 + (levels(key) + state.buildings[key].queued) / cluster
    return score


def _wage_rates(snap: Snapshot) -> tuple[dict[int, float], float]:
    """各州（已建成的非自给 / 非政府建筑）工资率的中位数，以及全国中位数。"""
    per_state: dict[int, float] = {}
    all_rates: list[float] = []
    for s in snap.states:
        rates = [b.wage_rate for k, b in s.buildings.items()
                 if b.levels > 0 and b.wage_rate and "subsistence" not in k and k not in (ADMIN, "building_barrack")]
        if rates:
            per_state[s.id] = median(rates)
            all_rates += rates
    return per_state, median(all_rates) if all_rates else 100.0


def _prices(gd: GameData, snap: Snapshot) -> dict[str, float]:
    base = gd.base_prices()
    return {g: (snap.prices.get(g, {}).get("price") or base.get(g, 0.0)) for g in base}


def _queued(snap: Snapshot, key: str) -> int:
    return sum(s.buildings[key].queued for s in snap.states if key in s.buildings)


def _support_reform(gd, snap, facts, projects, researched, costs, policy):
    """Prefer one staffed office for an attainable law, at its full ordinary ledger cost."""
    if (not policy or not facts.reform_target or not projects or facts.treasury.emergency
            or getattr(snap, "wars", None) is None or snap.wars
            or getattr(snap, "threatened", False) or snap.government_queue is None
            or not amount(facts.pending_bureaucracy) or not amount(snap.country.get("bureaucracy"))):
        return
    from agent.strategy import administration, project_costs

    pending = administration.pipeline(gd, snap)
    gap = facts.reform_target + facts.pending_bureaucracy - snap.country["bureaucracy"] - pending.bureaucracy
    method = policy["method"]
    pm = gd.pms[method]
    paper = pm["inputs"]["paper"]
    level = cfg()["production"]["administration"][method]
    queue_limit = max(1, int(facts.government_capacity / (facts.project_speed * policy["slots_per_office"])))
    if (gap <= 0 or _queued(snap, ADMIN) >= queue_limit or facts.treasury.balance <= facts.pending_weekly
            or administration.paper_room(gd, snap, facts) < paper):
        return
    upgrade = profile(snap)["industrialization"]["administration_upgrade"]
    budget = administration.reform_budget(gd, snap, facts, pending, upgrade)
    if not budget:
        return
    price, base, buy, sell = administration.paper_market(snap, facts)
    imbalance = (buy + pending.paper + paper - sell) / min(buy + pending.paper + paper, sell)
    increase = max(price, base * (1 + administration.PRICE_RANGE * imbalance)) - snap.prices["paper"]["price"]
    repricing = increase * (pending.existing + pending.paper + paper)
    choices = []
    for index, project in enumerate(projects):
        if project.args["building"] != ADMIN:
            continue
        state = snap.state(project.args["state"])
        row = state.buildings[ADMIN]
        if (not row.levels or row.queued or method not in row.current_pms or row.subsidized
                or not amount(row.employment) or not policy["min_staffed"] <= row.employment <= 1
                or not amount(state.infrastructure) or not amount(state.infrastructure_usage)
                or state.infrastructure - state.infrastructure_usage < policy["min_infrastructure"]
                or not amount(state.tax_capacity) or not amount(state.tax_capacity_usage)
                or state.tax_capacity_usage <= state.tax_capacity
                or not amount(state.uncollected_tax_amount) or state.uncollected_tax_amount <= 0):
            continue
        workers = sum(sum(gd.pms.get(pm_key, {}).get("employment", {}).values()) for pm_key in row.current_pms)
        if state.labor < max(workers, (row.employed or 0) / row.levels):
            continue
        cost = project_costs.estimate(gd, snap, project, researched, costs).operating_weekly
        if not amount(cost) or not 0 < cost + repricing <= budget:
            continue
        tax_gap = state.tax_capacity_usage - state.tax_capacity
        recovery = state.uncollected_tax_amount * min(1, cfg()["production"]["tax_capacity"][method] / tax_gap)
        choices.append((recovery / (cost + repricing), project.score, index, cost + repricing))
    if choices:
        relief, _, index, reserve = max(choices)
        project = projects[index]
        urgency = min(1, gap / max(level, facts.reform_target * .5))
        priority = policy["max_priority"] * (.65 + .25 * urgency + .1 * min(1., relief))
        if priority > project.score:
            reason = (f"改革行政 · {snap.state(project.args['state']).name} · 预计尚缺 {gap:.0f} 官僚，"
                      f"追加一级约 {level}，已核对纸张、雇佣与预算")
            args = dict(project.args, goal="改革行政", weekly_reservation=reserve, reservation_source="reform")
            projects[index] = replace(project, score=priority, why=reason, args=args)


def steel_frame_multiplier(c: dict, researched: set[str], outputs: list[str]) -> float:
    """攻略：切钢框架前先扩玻璃/钢/工具；触发科技研究后对这些产出的建筑加权。"""
    pre = c.get("steel_frame_prebuild") or {}
    if pre and any(t in researched for t in pre.get("trigger_techs", ())) \
            and set(outputs) & set(pre.get("goods", ())):
        return float(pre.get("multiplier", 1.5))
    return 1.0


def university_target(snap: Snapshot, uni: dict) -> int:
    """按识字率动态估算大学目标等级。"""
    target = int(uni.get("target_levels") or 0)
    if not target:
        return 0
    if uni.get("dynamic"):
        literacy = snap.country.get("literacy") or 0.0
        target = max(int(uni.get("min_levels", target)),
                     int(literacy * 100 * float(uni.get("per_literacy", 1.5))))
    return target



def candidates(gd, snap, researched, costs, facts=None):
    if facts is None:
        facts = derive(gd, snap if isinstance(snap, WorldSnapshot) else WorldSnapshot.capture(snap))
    spec, country = cfg()["construction"], profile(snap)
    funding = facts.funding
    private_growth = (country.get("construction_finance", {}).get("private_expansion")
                      if funding and funding.private_expansion_points > 0 else None)
    short_only = facts.government_capacity <= 0
    if facts.treasury.emergency or (short_only and not (private_growth and funding.short_public_points > 0
                                                        and funding.short_public_cash > 0)):
        return []
    industry = country.get("industrialization")
    c = snap.country
    prices = _prices(gd, snap)
    wages, national = _wage_rates(snap)
    skip = set(cfg()["skip_buildings"])
    laws = {law.key for law in snap.laws.values() if law.key}
    inputs = max((facts.shortages.get(g, 0) for g in MATERIALS), default=0)
    queued_admin = industrial_supply.public_queue(snap, ADMIN, "administration", 50)
    queued_uni = _queued(snap, UNIVERSITY)
    bureaucracy = c.get("bureaucracy")
    deficit = 0 if bureaucracy is None else max(0, facts.bureaucracy_target - bureaucracy - queued_admin)
    gap = facts.innovation_gap
    if gap is None:
        gap = university_target(snap, country.get("universities", {})) - sum(
            s.buildings[UNIVERSITY].levels for s in snap.states if UNIVERSITY in s.buildings)
    gap -= industrial_supply.public_queue(snap, UNIVERSITY, "innovation", 1)
    supply = industrial_supply.forecast(gd, snap, researched, laws, facts) if industry else None
    bottlenecks = (materials.frame_bottlenecks(gd, snap, researched, laws, funding.hiring,
                                               multiplier=funding.capacity_multiplier) if funding else {})
    flow = max(0, facts.treasury.balance - facts.pending_weekly + (funding.draw if funding else 0))
    expansion = flow / max(1, c.get("income") or 0)
    room = min(1, facts.expansion_room)
    campus = max((b.levels + b.queued for s in snap.states
                  if (b := s.buildings.get(UNIVERSITY))), default=0)
    iron_frame = spec["construction_pm"]["iron"]
    landings = {i["state"] for i in getattr(snap, "invasions", ())
                if i.get("state") and i.get("targeted") and i.get("naval") and i.get("ended") is False}
    fort_cap = country.get("defense", {}).get("fort_levels", cfg()["defense"].get("fort_levels", 0))
    # Price the next wave of frame conversions against current iron supply.
    wooden = sum(row.levels for s in snap.states if (row := s.buildings.get(SECTOR))
                 and "pm_wooden_buildings" in row.current_pms)
    iron_demand = 0
    if wooden and economy.pm_unlocked(gd, iron_frame, researched, laws):
        extra = wooden * gd.pms[iron_frame]["inputs"]["iron"]
        iron_demand = min(1, extra / max(1, snap.prices.get("iron", {}).get("sell") or 0))
    cache, result = {}, []
    for s in snap.states:
        labor = s.labor
        infra = (s.infrastructure_usage or 0) - (s.infrastructure or 0)
        access = s.isolated or infra > 0
        tax_gap = max(0, (s.tax_capacity_usage or 0) - (s.tax_capacity or 0)) if s.tax_capacity is not None else 0
        for key, row in s.buildings.items():
            if short_only and key != SECTOR:
                continue
            if not row.can_queue or key not in gd.buildings or s.id < 0:
                continue
            if s.isolated and key not in (RAILWAY, PORT):
                continue
            goal, utility = "", 0
            if key == FORT and s.name in landings and labor >= 1000 and row.levels + row.queued < fort_cap:
                # Naval preparation can last months. Fund fort levels on the
                # actual target coast while the landing is still contested.
                goal, utility = "海岸防御", 880
            elif key == SECTOR:
                method = materials.frame(gd, row)
                if private_growth and (method not in row.current_pms or not expansion_site(gd, s, method, private_growth)):
                    continue
                frame_inputs = gd.pms[method]["inputs"]
                pressure = max((facts.shortages.get(g, 0) for g in frame_inputs), default=0) if industry else inputs
                if not s.incorporated or access or pressure > .65 + .2 * room or (flow <= 0 and not private_growth):
                    continue
                if industry and (labor < 1500 or (row.levels and row.employment is not None and row.employment < .7)):
                    continue
                goal = "扩容"
                # Extra capacity has higher marginal value where existing
                # throughput is small relative to sustained free cash flow.
                leverage = flow / max(1, facts.government_capacity * facts.unit_cost)
                utility = (60 + min(65, expansion * 250) + min(150, 250 * leverage)) / (1 + pressure * (1 - .6 * room))
                if industry:
                    # Service the existing treasury and private investment pool
                    # before tying scarce early points up in multi-month jobs.
                    pool_backlog = min(1, max(0, c.get("investment_pool_change") or 0) /
                                       max(1, facts.unit_cost * facts.government_capacity))
                    utility *= 1 + min(1, 1.5 * leverage) + .35 * pool_backlog
                    if not c.get("construction_used") and not snap.government_queue:
                        utility = max(utility, 310)
                    if facts.distress and "wood" in frame_inputs:
                        # Penalize the marginal bill continuously. The supply
                        # ledger already enforces a hard post-expansion limit.
                        wood = facts.shortages.get("wood", 0)
                        squeeze = min(1, max(0, (wood - .35) / .42))
                        utility *= 1 - squeeze * (.65 - .3 * room)
                    if funding:
                        if funding.gap < 1:
                            continue
                        # A short sector can be worth much more than a long
                        # plant when both queues can pay for sustained growth.
                        priority = (230 + 245 * funding.pressure) / (1 + .45 * pressure)
                        utility = max(utility, priority)
                        goal = "扩容"
            elif key == ADMIN and s.incorporated:
                if deficit or (tax_gap and not industry):
                    goal = "行政"
                    utility = 35 + min(80, deficit / 12) + min(55, tax_gap / 8)
                    if industry:
                        # A large local tax gap alone says nothing about
                        # whether the next level pays for its paper and wages.
                        yield_per_point = (s.uncollected_tax_amount or 0) / max(1, tax_gap)
                        utility += min(35, yield_per_point) + min(65, max(0, -bureaucracy) / 6)
                        if bureaucracy >= 0 and facts.shortages.get("paper", 0) > .3:
                            utility *= .4
            elif key == UNIVERSITY and s.incorporated and gap > 0 and labor >= 500:
                goal = "创新"
                utility = 45 + min(40, gap * 2) + room * min(95, gap * 5) / (1 + queued_uni)
                if industry:
                    if campus < industry["campus_levels"]:
                        utility += 125 if row.levels + row.queued else 25
                    elif row.levels + row.queued >= country["universities"]["max_per_state"]:
                        utility *= .45
                    if gap >= 5:
                        utility += min(105, 4 * gap) / (1 + queued_uni)
                    utility *= 1 + .1 * min(1, (s.population or 0) / 15_000_000)
            elif key in (RAILWAY, PORT) and access:
                if key == RAILWAY and industry and not (snap.prices.get("engines", {}).get("sell") or 0):
                    continue
                goal, utility = "接入", 130 + min(60, max(0, infra)) + 30 * s.isolated
            elif key in (TRADE_CENTER, FINANCIAL, PORT):
                rule = country.get({TRADE_CENTER:"trade_center", FINANCIAL:"financial_districts", PORT:"ports"}[key], {})
                if row.levels + row.queued < rule.get("target_levels", 0) and s.incorporated:
                    goal, utility = "资本家" if key == FINANCIAL else "贸易与投资", 28 + 12 * inputs
            elif key not in skip:
                if supply and not supply.ready.get(key, True):
                    continue
                if not s.free_arable and s.free_arable is not None and any(x in key for x in ("farm", "plantation", "ranch")):
                    continue
                rate = row.wage_rate or wages.get(s.id, national)
                ck = key, round(rate)
                if ck not in cache:
                    cache[ck] = economy.building_economics(gd, key, prices, researched, laws,
                                                          rate * spec["wage_mix"] / 10000, costs.get(key))
                econ = cache[ck]
                if not econ.outputs or labor < econ.workers:
                    continue
                profit = max(0, econ.profit_per_construction or 0)
                utility = min(48, 9 * sqrt(profit)) * steel_frame_multiplier(spec, researched, econ.outputs)
                goal = "产业"
                needs = []
                for g, quantity in econ.outputs.items():
                    if quantity <= 0:
                        continue
                    pressure = facts.shortages.get(g, 0)
                    if g in ESSENTIALS:
                        needs.append((pressure * (165 if facts.distress else 105) + 18 * facts.distress, "民生 " + g))
                        if g == "grain" and facts.grain_at_risk and pressure > 0:
                            needs.append((110 + 170 * pressure, "变法备粮"))
                    if g in MATERIALS or g in ("paper", "coal", "steel"):
                        # Anticipate frame demand before the first observed shortage.
                        relief = pressure * 115
                        if g in ("iron", "tools", "wood"):
                            relief += room * (65 + 110 * pressure)
                        needs.append((relief, "原料 " + g))
                if needs:
                    relief, reason = max(needs)
                    if relief:
                        goal = reason
                        utility += relief
                if s.famine and set(econ.outputs) & {"grain", "fish", "meat", "groceries"}:
                    goal, utility = "饥荒", utility + 180
                utility /= 1 + max((facts.shortages.get(g, 0) for g in econ.inputs), default=0)
                # Tool shortages also depress mine profits. Keep future iron
                # demand separate so the two industries cannot starve each other.
                if econ.outputs.get("iron", 0) > 0 and 180 * iron_demand > utility:
                    goal, utility = "原料 iron", 180 * iron_demand
                if industry and key in (LOGGING, MINE, TOOLS):
                    # Price the next link even if an upstream shortage has
                    # temporarily turned the supplier's accounting profit red.
                    good = {LOGGING: "wood", MINE: "iron", TOOLS: "tools"}[key]
                    pressure = facts.shortages.get(good, 0)
                    expected = {"wood": .6 * room, "iron": .45 * iron_demand,
                                "tools": .3 * iron_demand + .15 * room}[good]
                    utility = max(utility, 65 + 170 * min(1, pressure + expected))
                    goal = "原料 " + good
                if supply:
                    upstream = supply.need.get(key, 0)
                    if key in supply.starter_states and s.id != supply.starter_states[key]:
                        continue
                    if upstream:
                        urgency = 115 + 150 * upstream
                        if key in (TOOLS, LOGGING, MINE):
                            urgency += 50 * supply.shortage.get(good, 0)
                        if urgency > utility:
                            goal, utility = "补齐工业投入", urgency
                    for g, deficit_units in bottlenecks.items():
                        if key != spec["supply_chains"]["producers"][g] or not econ.outputs.get(g):
                            continue
                        impact = min(1, deficit_units / max(1, econ.outputs[g] * 2))
                        urgency = (205 + 90 * impact) * (1 + .12 * funding.pressure)
                        if urgency > utility:
                            goal, utility = f"框架备料 {g}", urgency
                    if key == "building_paper_mill" and deficit > 0:
                        utility = max(utility, 70 + 230 * facts.shortages.get("paper", 0))
                        if (facts.reform_target and supply.starter_states.get(key) == s.id
                                and supply.paper_priority > utility):
                            utility, goal = supply.paper_priority, "改革供纸"
                    if key == LOGGING:
                        utility += 80 * facts.shortages.get("wood", 0)
                    if key == "building_rice_farm" and facts.grain_at_risk:
                        utility += 40
                    # Replacing a full subsistence rice farm with a smaller
                    # plantation/ranch can destroy more jobs than it creates.
                    if any(t in key for t in ("farm", "plantation", "ranch")):
                        rice = s.buildings.get("building_subsistence_rice_farm")
                        if rice and rice.levels and not s.famine:
                            displaced = (rice.employed or 0) / rice.levels
                            if displaced > econ.workers:
                                utility *= max(.4, econ.workers / displaced)
                if not s.incorporated:
                    utility *= .65
                if row.levels and row.employment is not None and row.employment < .6:
                    utility *= .4
            if access and goal != "接入":
                utility *= .35
            if industry and key in (SECTOR, MINE, TOOLS, LOGGING, UNIVERSITY, ADMIN):
                utility *= _industry_location(s, key, industry["sector_cluster_levels"])
                if key == SECTOR and private_growth:
                    # The early cluster penalty should not keep a staffed,
                    # funded sector behind every long project in a mature state.
                    utility = max(utility, priority)
            if utility > 0:
                utility /= 1 + .4 * row.queued
                why = f"{goal} · {s.name} · 效用 {utility:.1f}"
                if key == SECTOR and funding:
                    why += f"，已装 {funding.current:.0f} 点，公私资金可支撑 {funding.target:.0f} 点"
                result.append(Decision("build", {"state": s.id, "building": key, "goal": goal}, why, utility))
    if industry and facts.reform_target:
        _support_reform(gd, snap, facts, result, researched, costs, industry.get("reform_office"))
        # A voluntary service can need scores of offices. With the ordinary
        # buffer already covered, allow just the one fully priced office above.
        # Keep normal deficit recovery and bills already being enacted intact.
        from agent.strategy.institutions import SERVICES
        if (facts.reform_basis and facts.reform_basis[0] in SERVICES and not facts.enacting
                and amount(bureaucracy) and amount(facts.pending_bureaucracy)
                and bureaucracy - facts.pending_bureaucracy >= country["institution_bureaucracy_buffer"]):
            result = [d for d in result if d.args["building"] != ADMIN or d.args["goal"] == "改革行政"]
    if country.get("living_standards"):
        result = living_standards.prioritize(gd, snap, facts, result, wages, national, costs)
    return sorted(result, key=lambda d: (-d.score, d.args["state"], d.args["building"]))
