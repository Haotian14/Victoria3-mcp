"""Active journal management over the same candidates as the monthly planner.

prioritize and finalize are pure with respect to strategy memory. Only the
runner calls record before sending and after verifying an admitted batch.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

from agent.observe import TAX_LEVELS, plain_data
from agent.game import Date
from agent.strategy import journal_crises, journal_objectives, journal_urbanization, recognition, research
from agent.strategy.config import Decision, profile
from agent.strategy.intents import intent
from agent.strategy.journal_conditions import VOTING, catalog, number
from agent.strategy.journal_rules import PETITIONS, analyze
from agent.strategy.journal_tracker import alerts, begin, calendar, gap, record, trends


__all__ = ["prioritize", "finalize", "record", "alerts"]
DEFENSE = {"defend_invasion", "mobilize", "raise_conscripts", "commander_order", "upgrade_army"}
FARMS = {"building_rice_farm", "building_wheat_farm", "building_maize_farm",
         "building_millet_farm", "building_rye_farm"}
EDUCATION = {"law_religious_schools", "law_private_schools", "law_public_schools"}


def _policy(item, target, world):
    kind, args = item.kind, item.args
    if target == "food":
        return ((kind == "set_decree" and args.get("decree") in ("紧急救济", "Emergency Relief"))
                or (kind == "build" and args.get("building") in FARMS)
                or (kind == "trade_policy" and args.get("goods") == "grain" and
                    (args.get("side"), args.get("policy")) in (("Import", "TariffsNone"), ("Export", "TariffsHigh"),
                                                              ("Export", "TariffsMax")))
                or (kind in ("research", "queue_research") and args.get("tech") == "intensive_agriculture"))
    if target == "sol":
        return (kind == "set_tax" and world.tax_level in TAX_LEVELS and args.get("level") in TAX_LEVELS
                and TAX_LEVELS.index(args["level"]) < TAX_LEVELS.index(world.tax_level)
                or kind == "toggle_consumption_tax" and args.get("on") is False)
    if target == "literacy":
        return ((kind == "set_decree" and args.get("decree") in ("促进社会流动", "Promote Social Mobility"))
                or (kind == "set_institution" and args.get("institution") in ("教育", "Education"))
                or (kind in ("enact_law", "law_commitment") and args.get("law") in EDUCATION))
    if target == "voting":
        return kind == "enact_law" and args.get("law") in VOTING
    if target == "embassy":
        return kind == "request_embassy"
    if target == "bureaucracy":
        return kind in ("build", "set_pm") and args.get("building") == "building_government_administration"
    if target == "relations":
        return (kind == "diplomacy" and args.get("action") in ("improve_relations", "increase_relations")
                and world.partner_ranks.get(args.get("country")) == 7)
    if target == "peace":
        return kind == "white_peace"
    if target == "defense":
        return kind in DEFENSE
    if target == "cash":
        return kind == "pause" or kind == "subsidy" and args.get("on") is False
    return False


def _matches(gd, world, item, target):
    category, key, *location = target
    args = item.args
    if location and args.get("state") != location[0]:
        return False
    if category == "policy":
        return _policy(item, key, world)
    if category == "response":
        return item.key == key
    if category == "relief_trade":
        return item.kind == "trade_policy" and (item.key, args.get("policy")) == key
    if category == "law":
        return item.kind in ("enact_law", "law_commitment") and args.get("law") == key
    if category == "legislation":
        return item.kind == "enact_law" and args.get("law") == key
    if category == "exit":
        group = gd.laws.get(key, {}).get("group")
        current = world.laws.get(group)
        return (current and current.key == key and item.kind in ("enact_law", "law_commitment")
                and args.get("law") != key and gd.laws.get(args.get("law"), {}).get("group") == group)
    if category == "tech":
        return item.kind in ("research", "queue_research") and args.get("tech") == key
    if category == "building":
        return item.kind == "build" and args.get("building") == key
    if category == "group":
        return item.kind == "build" and gd.buildings.get(args.get("building"), {}).get("group") == key
    if category == "institution":
        return item.kind == "set_institution" and args.get("institution") == key
    if category == "pm":
        return item.kind == "set_pm" and args.get("pm") == key
    if category == "urban":
        if item.kind != "build" or args.get("state") != key:
            return False
        state = world.state(key)
        if not state or state.isolated:
            return False
        building = gd.buildings.get(args.get("building"), {})
        existing = state.buildings.get(args.get("building"))
        return (existing is None or existing.can_queue) and building.get("group") in journal_urbanization.INDUSTRY
    if category == "stability":
        return args.get("state") == key and _policy(item, "food", world)
    if category == "import":
        return (item.kind == "trade_policy" and args.get("goods") == key and args.get("side") == "Import"
                and args.get("policy", "").startswith("Subventions"))
    return False


def _supply(gd, w, facts, row, items, targets):
    """Add only fully priced, reversible orders. Leave admission to the ledger."""
    for target in sorted(targets):
        category, key = target[:2]
        if category == "tech":
            done = set(w.researched)
            if key in done or key == w.researching or key in (w.research_queue or ()):
                row["feasibility"] = "in_progress"
                continue
            path = research._path(gd, key, done, research.blocked_technologies(w))
            if not path:
                gap(row, "policy", key, "前置科技未解锁或目标不可研究")
                continue
            step = path[0]
            targets.add(("tech", step))
            if w.researching or w.research_queue or w.wars or w.threatened or facts.treasury.emergency:
                continue
            if not any(i.kind == "research" and i.args.get("tech") == step for i in items):
                d = Decision("research", {"tech": step}, f"日志要求研究 {key}，先处理可研究的前置")
                items.append(intent(gd, w, d, "科研", 200, conflicts=("research",), source=row["key"]))
        elif category == "import":
            market = w.prices.get(key) or {}
            price, base, buy, sell = (number(market.get(k)) for k in ("price", "base", "buy", "sell"))
            if not price or not base or not buy or sell is None or min(price, base, buy, sell) < 0:
                gap(row, "observation", f"prices.{key}", "缺少进口价格或订单，无法估算补贴")
                continue
            if facts.treasury.emergency or facts.treasury.balance <= 0 or price / base > 1.2:
                row.update(feasibility="blocked", decision="defer",
                           reason="价格仍高于完成线或财政不允许持续补贴，先等待供需修复")
                continue
            d = Decision("trade_policy", dict(goods=key, side="Import", policy="SubventionsLow"),
                         f"{row['name']}，以最低一档进口补贴满足条件")
            offer = intent(gd, w, d, "贸易", 65, source=row["key"])
            if offer.cost.weekly > facts.treasury.balance or not facts.treasury.covers(offer.cost.weekly):
                row.update(feasibility="blocked", decision="defer", reason="补贴开支可能抵消全部周结余")
                continue
            # Two policies for one side of one good share a ledger key.
            # Retain the competing policy if the subsidy cannot be admitted.
            if not any(_matches(gd, w, i, target) for i in items):
                items.append(offer)


def _button(item, rows, world):
    """Resolve a vetted button against this scan, including duplicate JE keys."""
    args = item.args
    matches = [(row, old, option) for _, _, row, old in rows
               if row["key"] == args.get("entry") and (
                   not args.get("instance_id") or row["instance_id"] == str(args["instance_id"]))
               for option in row["options"] if option["name"] == args.get("button")]
    if len(matches) != 1:
        return replace(item, blocked="未能唯一定位本次观测的日志按钮"), []
    row, old, option = matches[0]
    key = row["key"]
    reason = item.blocked
    if row["instance_id"] and not args.get("instance_id"):
        decision = replace(item.decision, args={**args, "instance_id": row["instance_id"]})
        item = replace(item, decision=decision, key=f"{item.key}:{row['instance_id']}")
    if not row["active"] or row["ambiguous"] or world.journal.get("complete") is False:
        reason = "日志不完整或存在同名实例，禁止操作"
    elif not option["possible"] or option["selected"] or option["cooldown"]:
        reason = "按钮不可用、冷却中或已经生效"
    elif option["cost"] not in (None, 0):
        reason = "按钮另有未预留的资源花费"
    elif old.get("sent", {}).get(item.key):
        reason = "该实例已有成功或待核实的操作回执，禁止重发"
    elif key in PETITIONS and row["petition"].get("extension") == option["name"]:
        option["reason"] = row["petition"]["recommendation"]
    elif (key == "je_opium_obsession" and world.country.get("opium_target") is True and
          option["name"] in profile(world).get("opium", {}).get("ban_buttons", ())):
        option["reason"] = "禁烟将降低 20% 权威，和平禁烟期间才会推进"
        authority = number(world.country.get("authority"))
        if profile(world).get("opium_war") != "continue_resistance":
            reason = "和平优先，禁止为旧抵抗分支追加禁令"
        elif row["feasibility"] == "too_late":
            reason = "即使立即禁烟也无法达标"
        elif authority is None or authority < profile(world)["opium"]["ban_authority"]:
            reason = "权威不足以维持禁令与应急缓冲"
    else:
        reason = "没有核实该按钮对当前目标的收益及代价"
    if reason:
        option.update(decision="defer", reason=reason)
        return replace(item, blocked=reason), [row["id"]]
    option["decision"] = "propose"
    return item, [row["id"]]


def _grain_project(world, items, row):
    """Favor one already priced source of grain, never a grain-consuming processor."""
    if not row.get("food", {}).get("signals"):
        return
    options = []
    for item in items:
        building = item.args.get("building")
        if item.kind != "build" or item.blocked or building not in FARMS:
            continue
        s = world.state(item.args.get("state"))
        b = s.buildings.get(building) if s else None
        if not b or not b.can_queue or b.queued or not s.incorporated or s.isolated:
            continue
        if b.levels and b.employment is not None and b.employment < .6:
            continue
        options.append((s, item))
    if not options:
        return
    state, chosen = max(options, key=lambda pair: (pair[0].famine, pair[1].priority))
    prior = row.get("obstruction") or {}
    repeated = (prior.get("objective") == "grain" and prior.get("months", 0) >= 2
                and world.date.months_since(Date.parse(prior["date"])) == 1)
    bonus = (16 if state.famine else 8) + (12 if repeated else 0)
    row["food"].update(project=chosen.key, bonus=bonus)
    row["reason"] += f"。优先比较{state.name}直接产粮项目，不将食品加工计入粮食供给"


def _law_paths(gd, world, facts, memory, row, items, targets):
    """Match one live bill or an existing eligible candidate per alternative group."""
    for goal in sorted(targets):
        if goal[0] != "law_choice" and not (goal[0] == "law" and goal[1] == facts.enacting):
            continue
        targets.remove(goal)
        options = goal[1:]
        labels = {key: gd.name("laws", key) or key for key in options}
        path = dict(options=list(options), selected=None)
        row.setdefault("law_paths", []).append(path)
        if facts.enacting:
            if facts.enacting in options:
                active = world.country.get("law_enactment") or {}
                path.update(status="enacting", selected=facts.enacting,
                            remaining_days=number(active.get("remaining_days")), success=number(active.get("success")),
                            stall=number(active.get("stall")), setbacks=number(active.get("setbacks")))
                message = f"正在推行{labels[facts.enacting]}，不另起互斥法案"
                if path["remaining_days"] is not None:
                    message += f"，距下次检查点约 {path['remaining_days']:g} 天"
                if path["success"] is not None:
                    message += f"，当前检查点成功概率 {path['success']:.1%}"
                row.update(decision="observe", feasibility="in_progress", reason=message)
            else:
                path.update(status="busy", current=facts.enacting)
                row.update(decision="defer", feasibility="blocked",
                           reason=f"立法槽由{gd.name('laws', facts.enacting) or facts.enacting}占用，完成后重评可用路径")
            continue
        candidates = [i for i in items if i.kind == "enact_law" and i.args.get("law") in options]
        ready = [i for i in candidates if not i.blocked and "legislation" in i.conflicts
                 and memory.blocked.get(i.key, 0) <= facts.month]
        if ready:
            best = max(ready, key=lambda i: (i.priority, i.decision.score))
            chosen = best.args["law"]
            path.update(status="candidate", selected=chosen)
            targets.add(("legislation", chosen))
            row["reason"] = f"{'、'.join(labels.values())}任选其一，优先使用已通过政治筛选的{labels[chosen]}候选"
        else:
            reasons = [i.blocked or "受冷却或互斥条件限制" for i in candidates]
            message = "、".join(labels.values()) + "暂无可行候选"
            if reasons:
                message += "，" + "，".join(dict.fromkeys(reasons))[:150]
            path.update(status="blocked", reason=message)
            row.update(decision="defer", feasibility="blocked", reason=message)
            gap(row, "action", "law_choice", message)


def _obstruction(row):
    """Count distinct consecutive monthly refusals of the same objective."""
    previous = row.get("obstruction") or {}
    row["obstruction"] = None
    if not row["actions"]:
        return
    primary = (row.get("food") or {}).get("project")
    urban = row.get("urbanization")
    if urban:
        action = row["actions"][0]
        objective = "urbanization:five" if urban["deficit"] else "urbanization:ten"
    elif primary:
        action = next((a for a in row["actions"] if a["id"] == primary), None)
        objective = "grain"
    else:
        action = row["actions"][0]
        objective = action["kind"] + "/" + str(action["args"].get("building") or action["id"])
    if not action or action["status"] != "rejected":
        return
    months = 1
    if previous.get("objective") == objective and (not urban or journal_urbanization.same_objective(urban, previous)):
        elapsed = Date.parse(row["date"]).months_since(Date.parse(previous["date"]))
        if elapsed in (0, 1):
            months = previous["months"] + elapsed
    row["obstruction"] = dict(objective=objective, date=row["date"], months=months,
                              code=action["code"], reason=action["reason"])
    if urban:
        row["obstruction"].update(five=urban["five"], required=urban["required"], has_ten=bool(urban["ten"]))
    if months >= 2:
        row["reason"] += f"。同一目标已连续 {months} 个月受阻，保留现有预算与施工限制"


def prioritize(gd, world, facts, memory, candidates, *, urgent=False):
    """Analyze every instance independently and link it to feasible policy work."""
    library = catalog()
    report, rows = begin(gd, world, memory, library, urgent)
    report["fragile_unity"] = facts.unity
    warning = journal_crises.warning(world, memory, rows)
    if warning:
        report["boxer_monitor"] = warning
    items, objectives = list(candidates), {}
    links = report["_links"] = {}
    for raw, spec, row, prior in rows:
        targets = analyze(gd, world, facts, raw, spec, row, library, memory.blocked)
        _law_paths(gd, world, facts, memory, row, items, targets)
        if row.get("urbanization"):
            trends(row, prior, calendar(world.date))
            journal_urbanization.readbacks(world, row, prior)
        if raw.get("active") is False or raw.get("partial"):
            row.update(active=raw.get("active") is not False, decision="defer", feasibility="blocked",
                       reason="未确认条目处于可操作状态，等待完整观测")
            targets.clear()
        elif not row["ambiguous"] and row["decision"] != "await_resolution":
            journal_crises.manage(world, facts, row, warning, items, memory.blocked, targets, report["complete"])
        if report["complete"] and not row["ambiguous"]:
            if row["active"] and row["decision"] != "await_resolution":
                journal_objectives.route_check(gd, world, facts, items, row, targets)
                if row.get("employment"):
                    journal_objectives.employment(world, facts, items, memory.blocked, row, prior, targets)
            if row.get("recognition") and (proposal := recognition.request(world, facts, memory, row)):
                targets.add(("policy", "embassy"))
                items.append(intent(gd, world, proposal, "条约", 170, key="embassy:" + proposal.args["partner"],
                                    conflicts=("treaty",), checks=("great_power", "free_incoming_embassy")))
            _supply(gd, world, facts, row, items, targets)
            _grain_project(world, items, row)
        row["targets"] = [list(t) for t in sorted(targets)]
        if not row["ambiguous"] and row["active"]:
            objectives[row["id"]] = targets
    urban = journal_urbanization.opportunities(gd, world, items, report)
    expansion = sorted({i.priority for i in items if i.kind == "build" and not i.blocked
                        and i.args.get("building") == "building_construction_sector"})
    changed = []
    by_id = {r["id"]: r for r in report["entries"]}
    occupied = {law for r in by_id.values() for path in r.get("law_paths", ())
                if path["status"] in ("enacting", "busy") for law in path["options"]}
    for item in items:
        if item.kind in ("enact_law", "law_commitment") and item.args.get("law") in occupied:
            item = replace(item, blocked=item.blocked or "立法槽已有在途法案，不重复启动互斥路径")
        if item.kind == "journal":
            item, refs = _button(item, rows, world)
        elif item.kind == "event":
            refs = [event["id"] for event in report["events"] if event["id"] in by_id
                    and event["event_id"] == item.args.get("event_id")]
        else:
            refs = [ref for ref, targets in objectives.items()
                    if any(_matches(gd, world, item, t) for t in targets)
                    and not (item.kind == "build" and by_id[ref].get("food")
                             and by_id[ref]["food"].get("project") != item.key)]
        if refs:
            # Prefer relevant opportunities without bypassing fiscal, military,
            # political, cooling-off, placement or production method checks.
            linked = [by_id[ref] for ref in refs]
            if report["complete"] and not item.blocked and item.kind not in ("journal", "event") and item.priority < 300:
                extra = max({"normal": 4, "high": 10, "critical": 16}[r["risk"]] for r in linked)
                if item.kind == "build":
                    extra = max(extra, *(r.get("food", {}).get("bonus", 0) for r in linked))
                    if any(r.get("urbanization") for r in linked):
                        location = urban.get(item.args.get("state"), {})
                        opportunities = {i["building"] for i in location.get("available", ())}
                        extra = ({1: 12, 2: 6}.get(location.get("projects"), 2)
                                 if item.args.get("building") in opportunities else 0)
                    if any(r.get("urbanization") or r.get("food") or r.get("boxer") or r.get("employment")
                           for r in linked):
                        # Neither tie-breaker may displace a critical expansion.
                        cap = next((p for p in expansion if p >= item.priority), None)
                        if cap is not None:
                            extra *= min(1, max(0, cap - item.priority - .01) / max(12, extra))
                    extra = min(extra, max(0, item.priority * .15))
                item = replace(item, priority=item.priority + extra,
                               decision=replace(item.decision, why=f"{item.decision.why}（{linked[0]['name']}）"))
            # Temporary object references never enter a receipt or a saved plan.
            links[id(item)] = refs
        changed.append(item)
    journal_urbanization.compare_sites(gd, world, facts, memory, items, changed, report)
    return changed, report


def finalize(report, plan):
    """Explain the ledger's result for each objective, not just proposed work."""
    links = report.pop("_links", {})
    contributions = report.pop("_contributions", {})
    by_id = {r["id"]: r for r in report["entries"]}
    rejections = Counter()

    def attach(item, rejected=None):
        projects = contributions.get(item.key, {}) if not rejected else {}
        for ref in dict.fromkeys((*links.get(id(item), ()), *projects)):
            row = by_id[ref]
            if rejected:
                rejections[ref] += 1
                if rejections[ref] > 4 and not row.get("urbanization"):
                    continue
            action = dict(id=item.key, kind=item.kind, args=plain_data(item.args), priority=item.priority,
                          status="rejected" if rejected else "approved", why=item.decision.why)
            if rejected:
                action.update(code=rejected.code, reason=rejected.reason)
            if ref in projects:
                action["contribution"] = projects[ref]
            row["actions"].append(action)
            if item.kind == "journal":
                for option in row["options"]:
                    if option["name"] == item.args["button"]:
                        option["decision"] = "defer" if rejected else "execute"
                        if rejected:
                            option["reason"] = rejected.reason

    for item in plan.approved:
        attach(item)
    for rejection in plan.rejected:
        attach(rejection.candidate, rejection)
    for row in report["entries"]:
        if row.get("urbanization"):
            journal_urbanization.describe(row)
        for option in row["options"]:
            if (option["possible"] and not option["selected"] and option["decision"] == "defer"
                    and not any(a["args"].get("button") == option["name"] for a in row["actions"])):
                gap(row, "policy", option["name"] or "button", option["reason"])
                row["reason"] += f"。暂缓「{option['name'] or '未命名按钮'}」，{option['reason']}"
        row["rejected_count"] = rejections[row["id"]]
        if any(a["status"] == "approved" for a in row["actions"]):
            row.update(decision="act", feasibility="admitted")
        elif row["actions"]:
            row.update(decision="defer", feasibility="blocked")
            row["reason"] += " 本轮受阻，" + row["actions"][0]["reason"]
        elif row["targets"] and row["feasibility"] == "undetermined" and report["complete"]:
            row.update(decision="defer", feasibility="no_candidate")
            gap(row, "action", "candidates", "当前无符合目标的安全候选，需重新核对前置条件、资源及冷却")
        elif row["feasibility"] == "undetermined" and row["trend"] in ("rising", "falling"):
            row["feasibility"] = "in_progress"
        if report["complete"]:
            _obstruction(row)
    report["summary"] = dict(observed=len(by_id), decisions=dict(Counter(r["decision"] for r in by_id.values())),
                             gaps=sum(len(r["gaps"]) for r in by_id.values()) + len(report["gaps"]),
                             closed=len(report["closed"]), missing=len(report["missing"]))
    return report
