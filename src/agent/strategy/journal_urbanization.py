"""Incremental urbanization from already justified industrial construction."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from math import ceil
import re

from agent.game import Date
from agent.strategy import economy, materials
from agent.strategy.config import cfg, profile
from agent.strategy.facts import amount
from agent.strategy.journal_conditions import number
from agent.strategy.journal_tracker import gap


# 1.15.3 common/building_groups/00_building_groups.txt. Use the four groups
# with explicit +20, not the non-buildable urban center itself.
INDUSTRY = {"bg_light_industry", "bg_heavy_industry", "bg_military_industry", "bg_ship_construction"}
# Government administration (bg_bureaucracy) and universities (bg_technology)
# inherit +20 from bg_government. bg_construction carries +5 explicitly.
# Credit these projects only after ordinary admission; never boost them here.
SUPPORT = {"bg_technology": 20, "bg_bureaucracy": 20, "bg_construction": 5,
           "bg_mining": 10, "bg_logging": 5}
# common/static_modifiers/00_code_static_modifiers.txt and technology/technologies/30_society.txt
REDUCTIONS = {"joint_stock_companies": 10, "investment_banks": 15, "corporate_management": 25}


def _share(row, total):
    """Only trust a localized percentage that maps to an integral state count."""
    for outcome in row["live_outcomes"]:
        condition = outcome["conditions"]
        if not any(label in condition.lower() for label in ("城镇中心", "urban center", "urban centre")):
            continue
        found = re.search(r"(?:当前|currently)\s*[:：]?\s*(\d{1,3}(?:\.\d+)?)\s*[%％]", condition, re.I)
        if found and total:
            percent = float(found[1])
            n = round(total * percent / 100)
            precision = len(found[1].partition(".")[2])
            if 0 <= n <= total and abs(100 * n / total - percent) <= .5 * 10**-precision + 1e-6:
                return n
    return None


def _step(w, state, level, points):
    observed = number(getattr(state, "urbanization_per_level", None))
    if points is None:
        return None, "unavailable"
    base = 100 - sum(value for tech, value in REDUCTIONS.items() if tech in w.researched)
    # Other state-specific modifiers exist. A mismatch must not be treated as
    # evidence that one more building will cross the level threshold.
    step = observed if observed is not None else base
    if step > 0 and level * step <= points < (level + 1) * step:
        return step, "observed" if observed is not None else "technology_estimate"
    return None, "inconsistent"


def _points(gd, key):
    group = gd.buildings.get(key, {}).get("group")
    return 20 if group in INDUSTRY else SUPPORT.get(group, 0)


def _pending(gd, state):
    # Do not book queued projects as completed. Reserve their likely contribution
    # only when deciding whether another boost would duplicate one in the queue.
    return sum(_points(gd, k) * b.queued for k, b in state.buildings.items() if b.queued)


def readbacks(world, row, prior):
    """Keep the game's delay between a completed project and a new city level visible."""
    info = row.get("urbanization")
    if not info:
        return
    pending, results, reported = [], [], set()
    for order in prior.get("urban_work", ()):
        state = world.state(order["state"])
        b = state.buildings.get(order["building"]) if state else None
        center = state.buildings.get("building_urban_center") if state else None
        points = number(getattr(state, "urbanization", None))
        status = "unobserved"
        if b and b.levels >= order["expected_level"]:
            status = "building_complete"
            if points is not None and points > order["before"]:
                status = "growth_observed"
                if state.id not in reported:
                    reported.add(state.id)
                    row["reason"] += f"。{state.name}项目已建成，城镇化由 {order['before']:g} 升至 {points:g}"
        elif b and b.queued:
            status = "queued"
        if status != "growth_observed":
            pending.append(order)
        results.append(dict(id=order["id"], state=order["state"], status=status, urbanization=points,
                            center_level=center.levels if center else None))
    info["readbacks"] = results
    info["pending"] = pending


def analyze(gd, w, row, targets):
    regions = [s for s in w.states if s.incorporated]
    total = len(regions)
    levels, missing = {}, []
    for state in regions:
        building = state.buildings.get("building_urban_center")
        exists = getattr(state, "has_urban_center", None)
        level = number(building.levels) if building else None
        if exists is False and not level:
            level = 0
        if (level is None or level < 0 or not level.is_integer()
                or (exists is not None and exists != bool(level))):
            missing.append(state.id)
            continue
        levels[state.id] = int(level)
    row["goal"] = "至少 75% 的已整合州拥有五级城镇中心，且一州达到十级"
    if not total:
        row["reason"] = "没有已核验的已整合州，等待完整州清单"
        gap(row, "observation", "states.incorporated", row["reason"])
        return
    known = sum(n >= 5 for n in levels.values())
    tens = sum(n >= 10 for n in levels.values())
    required = ceil(total * .75)
    displayed = _share(row, total)
    if displayed is not None and not known <= displayed <= known + len(missing):
        gap(row, "observation", "urbanization.share", "界面比例与州等级不一致，仅列出可验证的州")
        displayed = None
    count = displayed if displayed is not None else known
    lower_bound = bool(missing and displayed is None)
    deficit = max(0, required - count)
    candidates, covered = [], []
    info = row["urbanization"] = dict(incorporated=total, five=count, ten=tens, required=required,
                                     deficit=deficit, unknown_states=missing, lower_bound=lower_bound,
                                     displayed_count=displayed, opportunities=candidates, queued=covered)
    if lower_bound:
        gap(row, "observation", "building_urban_center", f"{len(missing)} 州等级未核验，已保留其余州的判断")
    if not lower_bound:
        row["progress"].append(dict(kind="objective", key="urban_states", value=count, target=required,
                                    name="达五级的已整合州", ratio=count / required))
    # If the missing states alone could meet a threshold, do not divert work
    # on that threshold until the aggregate becomes observable.
    need_five = deficit > (len(missing) if lower_bound else 0)
    for state in regions:
        level = levels.get(state.id)
        goal = 5 if level == 4 and need_five else 10 if level == 9 and not tens else None
        if not goal or state.isolated:
            continue
        points = number(getattr(state, "urbanization", None))
        step, source = _step(w, state, level, points)
        pending = _pending(gd, state)
        gap_points = goal * step - points if step else None
        needed = ceil((gap_points - pending) / 20) if step else None
        if needed is not None and needed <= 0:
            covered.append(state.id)
            continue
        if (needed is not None and needed > 2) or (needed is None and pending):
            continue
        candidates.append(dict(state=state.id, name=state.name, level=level, goal=goal, points=points,
                               per_level=step, source=source, queued_points=pending, gap=gap_points,
                               projects=needed, available=[]))
        targets.add(("urban", state.id))
    candidates.sort(key=lambda c: (c["projects"] or 3, c["gap"] or 1e9, c["state"]))
    info["max_level"] = max(levels.values(), default=None)
    prefix = "至少" if lower_bound else ""
    row["reason"] = (f"五级及以上 {prefix}{count}/{total}（{count / total:.2%}），需 {required} 州，"
                     f"还差{'至多' if lower_bound else ''} {deficit} 州。十级及以上 {tens} 州")
    if covered:
        row["reason"] += f"，{len(covered)} 州已有在建项目接近达标"
    if not candidates and not covered and (need_five or not tens):
        row["reason"] += "，暂未找到一至两个工业项目即可达标的已知州"


def opportunities(gd, world, items, report):
    """Rank eligible locations without creating demand or bypassing queue limits."""
    targets = {}
    for row in report["entries"]:
        info = row.get("urbanization")
        if not info or not row["active"] or row["ambiguous"]:
            continue
        for location in info["opportunities"]:
            sid = location["state"]
            state = world.state(sid)
            for item in items:
                if item.kind != "build" or item.args.get("state") != sid or item.blocked:
                    continue
                key = item.args["building"]
                existing = state.buildings.get(key)
                if existing is not None and not existing.can_queue:
                    continue
                points = _points(gd, key)
                if existing is not None and points:
                    report.setdefault("_contributions", {}).setdefault(item.key, {})[row["id"]] = dict(
                        state=sid, name=state.name, before=location["points"], projected_points=points,
                        baseline_levels=existing.levels + existing.queued, goal=location["goal"])
                if gd.buildings.get(key, {}).get("group") not in INDUSTRY:
                    continue
                location["available"].append(dict(building=key, priority=item.priority))
            location["available"].sort(key=lambda p: -p["priority"])
            del location["available"][2:]
            if location["available"]:
                targets[sid] = location
    return targets


def describe(row):
    """Show the admitted contribution or the best actually considered alternative."""
    info = row["urbanization"]
    approved = [a for a in row["actions"] if a["status"] == "approved"]
    rejected = sorted((a for a in row["actions"] if a["status"] == "rejected"),
                      key=lambda a: -a["priority"])
    row["actions"] = approved + rejected[:4]
    if not row["actions"]:
        if info["opportunities"]:
            row["reason"] += "。候选州暂无合适的项目，不单为城镇化增建"
        return
    first = row["actions"][0]
    chosen = next((c for c in info["opportunities"] if c["state"] == first["args"].get("state")), None)
    if not chosen:
        return
    info["primary"] = first["id"]
    if approved:
        projected = Counter()
        for action in approved:
            if evidence := action.get("contribution"):
                projected[evidence["name"]] += evidence["projected_points"]
        estimates = "、".join(f"{name} +{points}" for name, points in projected.items())
        if estimates:
            row["reason"] += f"。按已批准项目预计城镇化 {estimates}，待建成后核验"
    else:
        forecast = (f"预计再建 {chosen['projects']} 个工业项目可到 {chosen['goal']} 级"
                    if chosen["projects"] else f"已达 {chosen['level']} 级，精确门槛待核验")
        row["reason"] += f"。候选{chosen['name']}，{forecast}"
    if comparison := info.get("site_choice"):
        comparison["approved"] = any(a["id"] == comparison["alternative"] for a in approved)
        row["reason"] += "。选址核验，" + comparison["reason"]


def same_objective(info, previous):
    """Progress, including a changed denominator, breaks a run of stalled months."""
    return (previous.get("five") == info["five"] and previous.get("required") == info["required"]
            and previous.get("has_ten") == bool(info["ten"])
            and not any(check["status"] == "growth_observed" for check in info.get("readbacks", ())))


def _supply_check(gd, world, facts, source, target):
    """Require matching production and conservative input cover at the alternate site."""
    key = source.args["building"]
    original, alternate = (world.state(i.args["state"]) for i in (source, target))
    for state in (original, alternate):
        if (not state or not state.incorporated or state.isolated or state.famine
                or not amount(state.infrastructure) or not amount(state.infrastructure_usage)
                or state.infrastructure - state.infrastructure_usage < 4):
            return "市场接入或基础设施余量不足"
        row = state.buildings.get(key)
        if (not row or not row.can_queue or row.queued or row.subsidized
                or row.levels and (not amount(row.employment) or row.employment < .8)):
            return "缺少可建、雇佣或排队核验"
    old, new = original.buildings[key], alternate.buildings[key]
    if old.levels != new.levels or set(old.current_pms) != set(new.current_pms):
        return "既有产线与备选地生产方式不同"
    demand, workers = Counter(), 0
    laws = {law.key for law in world.laws.values() if law.key}
    for group in gd.buildings[key]["pmgs"]:
        methods = gd.pmgs[group]["pms"]
        if new.levels:
            choices = [k for k in methods if k in new.current_pms]
            if len(choices) != 1:
                return "未读全现有生产方式"
        else:
            # For two new sites bound every unlocked method, not just the
            # method which would be most profitable at current market prices.
            choices = [k for k in methods if economy.pm_unlocked(gd, k, world.researched, laws)]
            if not choices:
                return "无法核实可用生产方式"
        maximum = Counter()
        for pm in choices:
            for good, quantity in gd.pms[pm]["inputs"].items():
                maximum[good] = max(maximum[good], quantity)
        demand.update({g: q for g, q in maximum.items() if q > 0})
        workers += max(0, max(sum(gd.pms[pm]["employment"].values()) for pm in choices))
    if not workers or alternate.labor < workers:
        return "备选州人力不足"
    producers = cfg()["construction"]["supply_chains"]["producers"]
    for good in demand:
        supplier = alternate.buildings.get(producers.get(good))
        if not supplier or not supplier.levels or not amount(supplier.employment) or supplier.employment < .8:
            return f"未核实备选州 {good} 的在产供应"
    reserved = materials.outstanding(gd, world, facts.funding.hiring if facts.funding else None,
                                     multiplier=facts.funding.capacity_multiplier if facts.funding else 1.)
    return materials.risk(world, demand, reserved)


def compare_sites(gd, world, facts, memory, base, ranked, report):
    """Swap at most two locations of the *same* already priced project.

    Exchanging slots and priorities retains the ranking of all other work.
    The ordinary coordinator still admits and charges the actual candidate.
    """
    if (not report["complete"] or not profile(world).get("industrialization")
            or world.wars != () or world.plays is None or world.threatened or world.country.get("conflict") is not False
            or world.government_queue is None or world.country.get("queue_government") != len(world.government_queue)
            or facts.treasury.emergency or any(s.famine for s in world.states)):
        return
    eligible = [r for r in report["entries"] if r.get("urbanization") and r["active"] and not r["ambiguous"]]
    if len(eligible) != 1:
        return
    row = eligible[0]
    prior, info = row.get("obstruction") or {}, row["urbanization"]
    if (not prior.get("objective", "").startswith("urbanization:") or prior.get("months", 0) < 3
            or world.date.months_since(Date.parse(prior["date"])) != 1 or not same_objective(info, prior)
            or info["lower_bound"]):
        return
    waiting = {order["state"] for order in info["pending"]} | set(info["queued"])
    if len(waiting) >= max(1, info["deficit"]):
        return
    nearer = {c["state"] for c in info["opportunities"]
              if c["source"] == "observed" and c["projects"] == 1 and not c["queued_points"]
              and c["state"] not in waiting}
    if not nearer:
        return
    links = report["_links"]
    protected = {k for i in ranked for k in i.requires}
    locks = Counter(lock for i in ranked for lock in i.conflicts)

    def protected_project(item):
        # The industrial policy pins each build to its own capacity lock.
        # A second user of that lock (e.g. a PM switch) rules out relocation.
        own = f"capacity:{item.args['state']}:{item.args['building']}"
        return (item.requires or item.key in protected or item.expires != str(world.date)
                or any(lock != own or locks[lock] > 1 for lock in item.conflicts)
                or any(q.get("building") == item.args["building"] and q.get("state_id") in (None, item.args["state"])
                       for q in world.government_queue)
                or memory.blocked.get(item.key, 0) > facts.month)

    leaders = {}
    for i, item in enumerate(ranked):
        if item.kind != "build" or item.blocked:
            continue
        k = item.args["building"]
        if k not in leaders or item.priority > ranked[leaders[k]].priority:
            leaders[k] = i
    choices = []
    for j, item in enumerate(ranked):
        if item.kind != "build" or item.args["state"] not in nearer or item.blocked:
            continue
        key = item.args["building"]
        i, group = leaders[key], gd.buildings.get(key, {}).get("group")
        original = ranked[i]
        goal = item.args.get("goal", "")
        if (i == j or original.priority <= item.priority or group not in {"bg_light_industry", "bg_heavy_industry"}
                or not (goal == "产业" or goal.startswith(("原料 ", "民生 ")))
                or protected_project(item) or protected_project(original)
                or original.cost != item.cost or not all(amount(v) and v >= 0 for v in vars(item.cost).values())
                or not item.cost.points or item.category != original.category
                or item.source != original.source or item.preconditions != original.preconditions
                or original.args != {**item.args, "state": original.args["state"]}
                or links.get(id(original)) or links.get(id(item)) != [row["id"]]
                or not 0 < base[j].priority <= base[i].priority < 300 or base[j].priority < .92 * base[i].priority):
            continue
        choices.append((base[j].priority / base[i].priority, i, j))
    for ratio, i, j in sorted(choices, reverse=True):
        original, item = ranked[i], ranked[j]
        reason = _supply_check(gd, world, facts, original, item)
        comparison = dict(original=original.key, alternative=item.key, utility_loss=1 - ratio)
        if reason:
            info.setdefault("site_choice", dict(comparison, changed=False, reason=reason))
            continue
        name = world.state(item.args["state"]).name
        note = f"同项目同预算，优先比较{name}，效用差 {1 - ratio:.1%}，预计一项即可跨过城镇门槛"
        chosen = replace(item, priority=original.priority,
                         decision=replace(item.decision, why=f"{item.decision.why}（{note}）"))
        ranked[i], ranked[j] = chosen, replace(original, priority=item.priority)
        links[id(chosen)] = links.pop(id(item))
        info["site_choice"] = dict(comparison, changed=True, reason=note)
        break
