"""根据当前目标、前置、剩余成本和局势分配研究槽。"""

from __future__ import annotations

from agent.gamedata import GameData
from agent.strategy import materials, qing
from agent.strategy.config import Decision, cfg, profile, tech_blacklist, tech_priority
from agent.strategy.facts import amount, fragile_points, traditionalism_cost


# 1.15.3 common/technology/eras and NTechnology.TECH_AHEAD_OF_TIME_PENALTY_FACTOR.
# Only used to price a change of order. GetCost minus GetProgress is authoritative.
ERA_POINTS = {"era_1": 7500, "era_2": 10000, "era_3": 12500, "era_4": 15000, "era_5": 17500}
EARLY_PENALTY = .25
INDUSTRIAL_GOALS = {"pneumatic_tools", "reinforced_concrete", "mechanized_workshops",
                    "improved_fertilizer", "dynamite"}


def blocked_technologies(world):
    """Defer high-risk goals only while the live national margin is critical."""
    blocked = tech_blacklist(world)
    sensitive = profile(world).get("research", {}).get("critical_unity_defer", ())
    if sensitive:
        unity = fragile_points(getattr(world, "journal", {}), world.country)
        if unity is not None and unity <= 1:
            blocked.update(sensitive)
    return blocked


def _path(gd: GameData, target: str, done: set[str], blocked: set[str] | None = None) -> list[str]:
    """目标科技还缺的前置，按先后（前置在前）。"""
    order: list[str] = []
    seen: set[str] = set()
    visiting: set[str] = set()
    forbidden = blocked or set()

    def visit(t: str) -> bool:
        if t in done or t in seen:
            return True
        if t in forbidden or t not in gd.techs or t in visiting or not gd.techs[t].get("can_research", True):
            return False
        visiting.add(t)
        for r in gd.techs[t].get("requires", []):
            if not visit(r):
                return False
        visiting.remove(t)
        seen.add(t)
        order.append(t)
        return True

    return order if visit(target) else []


def _available(gd, done, blocked):
    """Only offer immediately researchable nodes, including after the profile runs out."""
    for key, tech in gd.techs.items():
        if (key not in done and key not in blocked and tech.get("can_research", True)
                and all(req in done for req in tech.get("requires", ()))):
            yield key


def candidates(gd: GameData, researched: set[str], researching: str | None,
               priority: list[str] | None = None, blacklist: set[str] | None = None) -> list[Decision]:
    if researching:
        return []
    out: list[Decision] = []
    seen: set[str] = set()
    blocked = set(blacklist or ())
    available = set(_available(gd, researched, blocked))
    for target in (priority or cfg()["tech_priority"]):
        for t in _path(gd, target, researched, blocked):
            if t in available and t not in seen:
                seen.add(t)
                why = "优先科技" if t == target else f"{target} 的前置"
                out.append(Decision("research", {"tech": t}, why))
    # 优先表走完后：时代最早的生产科技优先，研究槽别空着；黑名单（时代 5 陷阱等）不补位
    rest = sorted(available - seen,
                  key=lambda k: (gd.techs[k]["era"], gd.techs[k]["category"] != "production", k))
    out += [Decision("research", {"tech": t}, "优先表外，按时代补位") for t in rest[:20]]
    return out


def due(world):
    if not world.researching:
        return True
    progress = world.country.get("research_status") or {}
    cost, done, speed = (progress.get(k) for k in ("cost_points", "progress_points", "minimum_weekly_progress"))
    if not all(map(amount, (cost, done, speed))) or speed <= 0:
        return True
    return cost - done <= speed * profile(world).get("research", {}).get("queue_weeks", 10)


def next_steps(gd, world, researched):
    """Map each available prerequisite to the goals it unlocks. Treat active research as next to finish."""
    done = set(researched)
    if world.researching:
        done.add(world.researching)
    goals = {}
    blocked = blocked_technologies(world)
    for goal in tech_priority(world):
        path = _path(gd, goal, done, blocked)
        if path:
            goals.setdefault(path[0], []).append((goal, len(path)))
    if not goals:
        # The observer uses these keys to request the actual cost, including
        # diffusion and era penalties. Do not queue the active technology again.
        goals = {key: [] for key in _available(gd, done, blocked)}
    elif ((qing.PAN in goals and qing.defer_pan_nationalism(world)) or
          all(goal in INDUSTRIAL_GOALS for targets in goals.values() for goal, _ in targets)):
        # A sole, risky prerequisite or an expensive industrial leap should
        # not hide affordable alternatives from the observer's cost queries.
        for key in _available(gd, done, blocked):
            goals.setdefault(key, [])
    return goals


def _fallback(gd, world, facts, available):
    """After national goals, prefer local supply fixes and affordable catch-up."""
    shortage = {}
    for pm in gd.pms.values():
        for tech in pm.get("techs", ()):
            if tech not in available:
                continue
            for good, quantity in pm.get("outputs", {}).items():
                pressure = facts.shortages.get(good, 0)
                if quantity > 0 and pressure > shortage.get(tech, (0, ""))[0]:
                    shortage[tech] = (pressure, good)
    threatened = bool(world.wars or world.threatened)
    factors = _cost_factors(gd, world, available)
    ranked = []
    for key in available:
        category = gd.techs[key]["category"]
        era = int(gd.techs[key]["era"].split("_")[-1])
        pressure, good = shortage.get(key, (0, ""))
        score = 50 + (10 if category == "production" else 0) + 30 * pressure
        why = f"缓解 {good} 短缺" if good else "补齐未完成科技"
        if threatened and category == "military":
            score += 70
            why = "战时补齐军事科技"
        factor, quote = factors.get(key, (1, ""))
        if quote:
            why += f"，{quote}"
        # Even if the game cannot quote a cost, avoid rushing far ahead.
        ranked.append(Decision("research", {"tech": key}, why, score * factor / era))
    return sorted(ranked, key=lambda d: (-d.score, d.args["tech"]))


def priorities(world, facts, spec):
    """Bonuses for problems that technology can actually relieve."""
    c = world.country
    laws = {law.key for law in world.laws.values()}
    pressure = facts.shortages
    boosts = {}
    def promote(key, value, reason):
        if value > boosts.get(key, (0, ""))[0]:
            boosts[key] = (value, reason)
    admin = c.get("bureaucracy")
    if admin is not None and admin < facts.bureaucracy_target:
        promote("central_archives", 52, "行政不足，提升税容并解锁纵列柜")
        paper = any(s.incorporated and (b := s.buildings.get("building_paper_mill")) and b.levels >= 5
                    for s in world.states)
        if paper and not c.get("max_companies"):
            promote("corporate_charters", 44, "具备造纸公司基础，解锁公司槽")
    rank_name = (c.get("rank_name") or "").lower()
    unrecognized = "未受认可" in rank_name or "unrecognized" in rank_name
    modernizing = any("现代化" in m["name"] or "modernization" in m["name"].lower() for m in world.movements)
    if (spec.get("modernization") and not modernizing
            and laws.intersection(spec["modernization"]) and unrecognized):
        promote("central_archives", 100 if admin is not None and admin < 0 else 77, "创造现代化运动的条件")
    if not laws.isdisjoint(spec.get("closed_trade", ())):
        promote("stock_exchange", 40, "解除贸易改革科技限制")
    elif unrecognized:
        promote("colonization", 35, "启动争取认可")
    if "law_traditionalism" in laws and amount(admin) and amount(c.get("bureaucracy_income")):
        need = traditionalism_cost(world) + profile(world).get("institution_bureaucracy_buffer", 500)
        if admin >= need and not any(o.key == "law_interventionism" and o.valid for o in world.options):
            promote("romanticism", 20, "行政已足，提供退出传统主义的农本主义选项")
    if (facts.innovation_gap or 0) > 4 and (c.get("innovation") or 0) >= 57:
        promote("dialectics", 58, "提高现有大学创新产出")
    if pressure.get("tools", 0) > .18:
        promote("mechanical_tools", 54, "提高工具与造纸产量")
    if max(pressure.get("iron", 0), pressure.get("coal", 0)) > .12:
        promote("atmospheric_engine", 65, "矿业增产")
        promote("watertube_boiler", 57, "升级矿井水泵")
    if any(s.incorporated and s.infrastructure is not None and s.infrastructure_usage is not None
           and s.infrastructure - s.infrastructure_usage < 5 for s in world.states):
        promote("railways", 57, "州基础设施趋紧")
    if facts.grain_at_risk or pressure.get("grain", 0) > .12 or any(s.famine for s in world.states):
        promote("intensive_agriculture", 70, "提高粮食产出")
    if world.wars or world.threatened or c.get("opium_target"):
        for rank, key in enumerate(spec.get("defense", ())):
            promote(key, 240 - rank * 30, "应对本国战争威胁")
    return boosts


def _industry_priorities(gd, world, facts, spec):
    """Only promote a production upgrade with an operating consumer."""
    if world.wars or world.threatened or facts.treasury.emergency:
        return {}
    bonuses = {}
    funding = facts.funding
    if funding and funding.gap > 0 and funding.utilization >= .97:
        for key, fraction in spec.get("construction_throughput", {}).items():
            if key in world.researched or key == world.researching:
                continue
            gain = materials.throughput_gain(gd, world, facts, fraction)
            if gain and gain <= funding.gap:
                bonuses[key] = (90, f"现有部门预计可增 {gain:.0f} 点，施工满载且材料和预算有余量")

    old = facts.previous_prices or {}
    for key, good, supplier, building in (
        ("improved_fertilizer", "grain", "fertilizer", "building_rice_farm"),
        ("mechanized_workshops", "clothes", "fabric", "building_textile_mill"),
        ("dynamite", "iron", "explosives", "building_iron_mine"),
    ):
        if key in world.researched or key == world.researching:
            continue
        orders = world.prices.get(supplier, {})
        previous = old.get(good, {})
        if (facts.shortages.get(good, 0) > .1 and (previous.get("buy") or 0) > (previous.get("sell") or 0)
                and amount(orders.get("buy")) and (orders.get("sell") or 0) > orders["buy"]
                and any((row := s.buildings.get(building)) and row.levels and (row.employment or 0) >= .8
                        and not s.isolated for s in world.states)):
            bonuses[key] = (55, f"{good} 连续缺货，已有开工建筑和 {supplier} 供给")
    return bonuses


def _order_with_unity_risk(world, ranked):
    if len(ranked) > 1 and qing.defer_pan_nationalism(world):
        for item in ranked:
            if item.args["tech"] == qing.PAN:
                item.why += "，全国激进压力较高，优先研究其他可行科技"
        ranked.sort(key=lambda d: d.args["tech"] == qing.PAN)
    return ranked


def _surcharge(gd, earlier, later):
    """One earlier discovery saves a quarter of the later cost per era of distance."""
    first, second = gd.techs.get(earlier), gd.techs.get(later)
    if not first or not second or first["category"] != second["category"]:
        return 0
    eras = list(ERA_POINTS)
    if first["era"] not in eras or second["era"] not in eras:
        return 0
    distance = eras.index(second["era"]) - eras.index(first["era"])
    return max(0, distance) * EARLY_PENALTY * ERA_POINTS[second["era"]]


def _cost_factors(gd, world, steps):
    """Price the next slot using live costs, partial progress and passive diffusion."""
    active = world.researching
    current = world.country.get("research_status") or {}
    waiting = 0
    if active and current.get("technology") == active:
        total, done, speed = (current.get(k) for k in ("cost_points", "progress_points", "minimum_weekly_progress"))
        if all(map(amount, (total, done, speed))) and speed > 0:
            waiting = max(0, total - done) / speed
    speed = world.country.get("innovation")
    cap = world.country.get("innovation_cap")
    if amount(speed) and amount(cap):
        speed = min(speed, cap)
    usable = amount(speed) and speed > 0
    quoted = {}
    spreads = {}
    for key in steps:
        remaining = world.technology_costs.get(key)
        if not amount(remaining) or remaining <= 0:
            continue
        spread = world.technology_spread.get(key)
        spread = spread if amount(spread) and spread > 0 and key != active else 0
        spreads[key] = spread
        # Cost is observed before the active tech finishes. Account for its
        # effect once, not again when it is already in the researched set.
        reduction = _surcharge(gd, active, key) if active not in world.researched else 0
        quoted[key] = max(0, remaining - reduction - spread * waiting)

    factors = {}
    for key, remaining in quoted.items():
        # Only credit a single observable future premium, not every future
        # goal on the list. Savings never exceed the actual price premium.
        saving = max((min(_surcharge(gd, key, other), max(0, price - ERA_POINTS[gd.techs[other]["era"]]))
                      for other, price in quoted.items()), default=0)
        spread = spreads[key]
        charge = remaining
        benefit = 1
        note = f"剩余 {world.technology_costs[key]:,.0f} 点"
        if remaining < world.technology_costs[key]:
            note += f"，开始时预计 {remaining:,.0f} 点"
        if usable and spread:
            weeks = remaining / (speed + spread)
            charge = weeks * speed
            # If passive completion is imminent, another useful discovery
            # can occupy the slot. Urgent defense only waits a queue window.
            horizon = ERA_POINTS["era_1"] / speed
            if world.wars or world.threatened:
                horizon = min(horizon, profile(world)["research"].get("queue_weeks", 10))
            benefit = min(1, max(0, remaining / spread - weeks) / max(1, horizon))
            note += f"，自然扩散每周至少 {spread:.1f} 点"
        if saving:
            note += f"，可抵消同类跨时代加价 {saving:,.0f} 点"
        # Relative completion time, normalized at one first-era tech. No hard
        # lower bound that makes a 40,000 point leap as cheap as 25,000.
        base = ERA_POINTS["era_1"]
        factors[key] = (benefit * 2 * base / (base + max(0, charge - saving)), note)
    return factors


def prioritize(gd, world, facts):
    priority = tech_priority(world)
    spec = profile(world).get("research")
    if not spec:
        return candidates(gd, world.researched, None, priority, blocked_technologies(world))
    if world.researching and (world.research_queue or not due(world)):
        return []
    steps = next_steps(gd, world, world.researched)
    if not steps:
        return []
    if not any(steps.values()):
        return _order_with_unity_risk(world, _fallback(gd, world, facts, steps))
    boosts = priorities(world, facts, spec)
    boosts.update(_industry_priorities(gd, world, facts, spec))
    factors = _cost_factors(gd, world, steps)
    ranked = []
    for key, goals in steps.items():
        if not goals:
            continue
        factor, quote = factors.get(key, (1, ""))
        best, why = -1, ""
        for goal, length in goals:
            extra, reason = boosts.get(goal, (0, "国家科研目标"))
            if goal in INDUSTRIAL_GOALS:
                # Do not chase an era surcharge or count a distant unlock
                # as imminent output from its first prerequisite.
                remaining = world.technology_costs.get(key)
                ceiling = ERA_POINTS[gd.techs[key]["era"]] * spec.get("industrial_cost_limit", 1.5)
                if not amount(remaining) or remaining > ceiling or length > 2:
                    extra, reason = 0, "暂缓高成本或远期工业升级"
                else:
                    extra /= length
            score = (max(20, 100 - 4 * priority.index(goal)) + extra) * factor / (1 + .12 * (length - 1))
            if goal in spec.get("construction_throughput", {}) and not extra:
                score *= .4
                reason = "施工投入、资金或研究成本条件尚未满足"
            if score > best:
                best, why = score, (goal + " 的前置，" if key != goal else "") + reason
        if quote:
            why += "，" + quote
        ranked.append(Decision("research", {"tech": key}, why, best))
    ranked.extend(_fallback(gd, world, facts, [key for key, goals in steps.items() if not goals]))
    ranked.sort(key=lambda d: -d.score)
    if not world.researching and len(ranked) < 3:
        # A final national target can be cooling down after a game rejection.
        # Let the ordinary conflict resolver admit a different accessible tech.
        spare = set(_available(gd, world.researched, blocked_technologies(world))) - steps.keys()
        ranked.extend(_fallback(gd, world, facts, spare))
    return _order_with_unity_risk(world, ranked)
