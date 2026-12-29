"""Read remaining requirements instead of lobbying indefinitely for obsolete goals."""
from __future__ import annotations

import re

from agent.strategy.config import fallback_route, law_route
from agent.strategy.journal_conditions import Check, text
from agent.strategy.journal_tracker import gap


def employment_check(world, raw, row):
    """1.15.3 00_urbanization.txt. The JE reports a population share; labor is not that share."""
    share = None
    gate = None
    for outcome in raw.get("outcomes") or ():
        if outcome.get("timeout"):
            continue
        condition = text(outcome.get("conditions"), 600)
        match = re.search(r"([（(]\*[）)]|X)[^；;]{0,40}自给农比例小于\s*35\s*[%％].{0,12}?"
                          r"当前为\s*(\d+(?:\.\d+)?)\s*[%％]", condition)
        if match and 0 <= float(match[2]) <= 100:
            # The displayed percentage may be rounded to 35% near the threshold.
            gate, share = match[1] != "X", float(match[2]) / 100
            break
    missing, evidence, targets = [], [], []
    if share is None:
        missing.append("pop_type_percent_country.peasants")
    else:
        evidence.append(f"自给农约占人口 {share:.1%}，需低于 35%")
    results = [gate]
    for group, old in (("lawgroup_land_reform", "law_serfdom"), ("lawgroup_taxation", "law_land_based_taxation")):
        active = getattr(world.laws.get(group), "key", None)
        if not active:
            missing.append(group)
            results.append(None)
        else:
            evidence.append(active)
            results.append(active != old)
            if active == old:
                targets.append(("exit", old))
    industry = next((ig for ig in world.igs if ig.name in ("实业家", "Industrialists")), None)
    if not industry or industry.marginal is None:
        missing.append("ig_industrialists.marginal")
        results.append(None)
    else:
        evidence.append("实业家已脱离边缘" if not industry.marginal else "实业家仍处于边缘")
        results.append(not industry.marginal)
    row["employment"] = dict(peasant_share=share, below_target=gate, industrialists_visible=bool(industry))
    met = False if False in results else None if None in results else True
    return Check(met, tuple(evidence), tuple(missing), tuple(targets))


def employment(world, facts, items, blocked, row, prior, targets):
    """Favor one viable, already requested industrial job source in a peasant-heavy state."""
    status = row["employment"]
    share = status["peasant_share"]
    previous = prior.get("peasant_share")
    if share is not None:
        row["reason"] = f"自给农占比约 {share:.1%}，目标低于 35%"
        if previous is not None and previous != share:
            row["reason"] += f"，较上次显示值变化 {(share - previous) * 100:+.1f} 个百分点"
    else:
        row["reason"] = "自给农人口占比未知，不能用可招劳动力替代"
    if status["below_target"] is not False or world.wars or world.threatened or facts.treasury.emergency:
        return
    best = []
    for item in items:
        if (item.kind != "build" or item.blocked or blocked.get(item.key, 0) > facts.month
                or item.priority <= 0 or not item.cost.points):
            continue
        building = item.args.get("building")
        if building not in ("building_textile_mill", "building_food_industry", "building_paper_mill",
                            "building_furniture_manufactory", "building_tooling_workshop"):
            continue
        state = world.state(item.args.get("state"))
        existing = state.buildings.get(building) if state else None
        if (not existing or not existing.can_queue or existing.queued or not state.incorporated or state.isolated
                or state.famine or existing.levels and (existing.employment is None or existing.employment < .8)):
            continue
        subsistence = sum(b.employed or 0 for k, b in state.buildings.items() if "subsistence" in k)
        if (not state.population or subsistence <= max(0, state.unemployed or 0)
                or not (item.args.get("goal") or "").startswith(("产业", "原料 ", "民生 "))):
            continue
        best.append((item.priority, subsistence / state.population, state.name, item.key))
    if not best:
        row["reason"] += "。没有同时满足招工、市场接入与需求条件的工业候选"
        return
    _, _, location, key = max(best)
    targets.add(("response", key))
    status.update(project=key, state=location)
    row["reason"] += f"。{location}有自给农劳动力，优先比较已有工业项目，建成后仍要核对实际人口占比"


def route_check(gd, world, facts, items, row, targets):
    """Respect route constraints and distinguish them from a transient missing candidate."""
    key = row["key"]
    if key not in ("je_liberalism_2", "je_liberalism_3", "je_corn_laws", "je_communism_2"):
        return
    needed = [(t[1],) for t in sorted(targets) if t[0] == "law"]
    needed.extend(tuple(path["options"]) for path in row.get("law_paths", ()) if path["status"] == "blocked")
    if not needed:
        return
    route = {law for _, law in (*law_route(world), *fallback_route(world))}
    available = {i.args.get("law") for i in items if i.kind in ("enact_law", "law_commitment") and not i.blocked}
    missing = [group for group in needed if not any(law in route or law in available
                                                   or law == facts.enacting for law in group)]
    if not missing:
        return
    current = {gd.laws[k]["group"] for group in missing for k in group}
    if not all(getattr(world.laws.get(group), "key", None) for group in current):
        gap(row, "observation", "law_groups", "部分现行法不可读，不推断当前改革是否已经满足")
        return
    names = ["或".join(gd.name("laws", k) for k in group) for group in missing]
    required = "与".join(names)
    row["route_gap"] = dict(required=[list(group) for group in missing],
                            active=[world.laws[g].key for g in sorted(current)])
    if key == "je_communism_2":
        reason = "不能为达成日志自行更换政体或劳动组织"
        if any(law in ("law_monarchy", "law_social_monarchy") for law in row["route_gap"]["active"]):
            reason += "，废君主制还有统一度损失风险"
    elif key == "je_liberalism_3":
        reason = "不能绕过言论与宗教改革的政治门槛及权威成本"
    else:
        reason = "贸易增长不能替代制定自由贸易，维持当前关税与财政约束"
    # Preserve observed progress on any other active part of a compound goal.
    note = f"{required}不在当前改革路线。{reason}，现行法或改革路线变化后重评"
    if row.get("feasibility") == "in_progress":
        row["reason"] += "。" + note
    else:
        row.update(decision="decline", feasibility="outside_policy", reason=note)
    row["gaps"] = [g for g in row["gaps"] if g["field"] != "law_choice"]
    gap(row, "policy", "law_route", note)
    # Do not favor unrelated expenditure for a known unreachable mandatory path.
    targets.clear()
