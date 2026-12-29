"""All policy outputs cross the same intent and resource boundary."""
from dataclasses import replace
from math import ceil

from agent.observe import WorldSnapshot
from agent.strategy import (budget, companies, construction, consumption, decrees, defense,
                            events, expansion, institutions, journal, operations, petitions, politics, privatization,
                            production, research, subsidies, trade, trade_reform)
from agent.strategy.allocation import Cost, ExecutionPlan, HORIZON, coordinate
from agent.strategy.config import Decision, profile
from agent.strategy.facts import derive
from agent.strategy.intents import intent


def legislation(gd, w, f, stall, blocked, failures=None):
    active = {law.key for law in w.laws.values()}
    requested = list(petitions.candidates(gd, w, f, blocked))
    yield from requested
    requested_laws = {i.key for i in requested if i.kind == "enact_law"}
    if not w.wars and not w.threatened and not f.enacting and (w.country.get("legitimacy") or 0) >= 60:
        for row in w.amendments:
            if (row["name"] in ("私人赎回付款", "Individual Redemption Payments")
                    and row.get("can_repeal") and row["group"] == "lawgroup_land_reform"):
                d = Decision("repeal_amendment", dict(amendment=row["name"]), "撤销降低农民生活水平的赎回修正案")
                yield intent(gd, w, d, "法律", 230, conflicts=("legislation",))
    for r in w.commitments:
        if (r["law"] in active and r.get("simple_transfer") and r["status"] != "pending"
                and r.get("binding_days_left") == 0):
            yield intent(gd, w, Decision("treaty_cleanup", dict(name=r["name"], law=r["law"]), "义务完成"),
                         "外交", 200, conflicts=("treaty",), checks=("no_exit_penalty",))
    fallback = politics.fallback_ready(w, stall)
    allowed = politics.guard_fragile_unity([(o.group, o.key) for o in w.options], f.unity)
    options = [o for o in w.options if o.key not in requested_laws and (o.group, o.key) in allowed
               and politics.forward_only(w, o.group, o.key)]
    if not f.enacting:
        funded = []
        for opt in options:
            quote = trade_reform.estimate(w, opt, pending_weekly=f.pending_weekly)
            if quote and not quote.allowed:
                d = Decision("enact_law", dict(law=opt.key), quote.reason)
                yield intent(gd, w, d, "法律", 0, key=opt.key, blocked=quote.reason, checks=("trade_budget",))
            else:
                funded.append(opt)
        options = funded
    viable = [o for o in options if blocked.get(o.key, 0) <= f.month]
    if not f.enacting and (w.wars or w.threatened):
        return
    reform = politics.reform(w, viable, f.enacting, fallback, stall=stall)
    if reform:
        reform.args["names"] = [i.name for i in w.igs if i.index in reform.args["members"]]
        yield intent(gd, w, reform, "改组", 220, key="reform", conflicts=("legislation",))
    if f.enacting:
        progress = w.country["law_enactment"]
        if politics.should_stop(progress):
            yield intent(gd, w, Decision("stop_enacting", dict(law=f.enacting), "连续受阻，成功率极低"),
                         "法律", 225, conflicts=("legislation",))
        return
    laws = politics.candidates(w, options, None, fallback)
    eligible = {d.args["law"] for d in laws}
    for opt in options:
        if opt.key in eligible:
            continue
        reason = politics.institution_block(w, opt) or opt.why_not or "合法性、推进或通过概率不足"
        d = Decision("enact_law", {"law": opt.key}, f"受阻 {opt.stall:.0%}", politics.pass_chance(opt))
        yield intent(gd, w, d, "法律", 0, key=opt.key, blocked=reason, checks=("valid_law", "pass_chance"))
    for rank, d in enumerate(laws):
        opt = next(o for o in options if o.key == d.args["law"])
        d.why += f"，受阻 {opt.stall:.0%}，集团净支持 {f.support[opt.key]:.0%}"
        yield intent(gd, w, d, "法律", 205 - rank, key=opt.key, conflicts=("legislation",),
                     cost=politics.law_cost(w, opt), checks=("valid_law", "pass_chance"))
    target = politics.commitment_target(w, viable, blocked)
    if not target or any(
            r["law"] == target.key or r["status"] == "pending" for r in w.commitments):
        return
    spec = profile(w)["diplomacy"]["law_commitment"]
    quote = trade_reform.estimate(w, target, pending_weekly=f.pending_weekly + spec["max_weekly_transfer"])
    if quote and not quote.allowed:
        return
    # After a refusal the law-wide cooldown can outlast the partner cooldown.
    # Stratify by real failures to avoid going straight back to the same capital.
    for partner in sorted(spec["partners"], key=lambda tag: (failures or {}).get(f"commit:{tag}:{target.key}", 0)):
        if w.partner_ranks:
            rank = w.partner_ranks.get(partner)
            if rank is None:
                continue
            estimate = politics.commitment_target(w, viable, blocked, rank)
            if estimate is None or estimate.key != target.key:
                continue
        else:
            estimate = target
        projected = politics.pass_chance(estimate)
        d = Decision("law_commitment", dict(partner=partner, law=target.key, days=spec["binding_days"]),
                     f"承诺后的支持情景评分 {projected:.3f}，需以提案生效后检查点为准")
        yield intent(gd, w, d, "条约", 180, key=f"commit:{partner}:{target.key}",
                     conflicts=("legislation", "treaty"), cost=Cost(weekly=spec["max_weekly_transfer"]),
                     checks=("no_existing_commitment", "acceptable_transfer"))


def policies(gd, w, f, memory, blocked, urgent):
    if w.events:
        ev = w.events[0]
        idx = events.pick(ev, w.country.get("tag", ""), w, f.unity, blocked=blocked)
        option = next((o for o in ev["options"] if o["option"] == idx), {})
        cost = events.option_cost(option)
        reason = events.event_reason(w, ev, idx, blocked=blocked)
        yield intent(gd, w, Decision("event", dict(event_id=ev["id"], option=idx), reason),
                     "事件", 500, cost=Cost(*cost) if cost else Cost(),
                     blocked="没有安全选项" if idx is None or cost is None else "")
        return
    if f.treasury.emergency:
        if not w.country.get("construction_paused"):
            yield intent(gd, w, Decision("pause", {}, "保护国库"), "财政", 400, key="pause")
    elif w.country.get("construction_paused") and not urgent:
        yield intent(gd, w, Decision("resume", {}, "恢复政府施工"), "财政", 400, key="resume")
    if not urgent or f.treasury.emergency:
        for d in subsidies.candidates(w):
            yield intent(gd, w, d, "补贴", 25 if d.args["on"] else 290)
    if not urgent and not f.treasury.emergency:
        for d in subsidies.startup(gd, w, f, memory):
            yield intent(gd, w, d, "补贴", 96 if d.args["on"] else 290)
    for d in defense.responses(w, urgent):
        yield intent(gd, w, d, "防御", 375 if d.kind == "white_peace" else 355)
    for d in operations.journal(w):
        yield intent(gd, w, d, "日志", 388, conflicts=("journal",))
    if urgent:
        # The interrupt adapter has no law options on ordinary weeks. A
        # targeted full review may find a new promise or a final deadline.
        if w.journal.get("journal_entries") and w.laws:
            yield from petitions.candidates(gd, w, f, blocked)
        return
    tax = budget.decide(w, f, memory.last_tax_change)
    if tax:
        yield intent(gd, w, tax, "税率", 250, key="tax")
    yield from legislation(gd, w, f, memory.law_stall, blocked, memory.failures)
    for d in operations.foreign(w, memory.diplo_offset):
        exclusive = (d.kind,) if d.kind != "proposal" else ()
        yield intent(gd, w, d, "外交", 32 + d.score, conflicts=exclusive)
    for d in operations.military(w, f):
        yield intent(gd, w, d, "军事", 320 if w.wars or w.threatened else 240 if d.kind == "disband" else 30)
    for d in defense.modernization(w):
        yield intent(gd, w, d, "军事", 78)
    techs = research.prioritize(gd, w, f)
    if not w.researching:
        for d in techs:
            yield intent(gd, w, d, "科研", 200, conflicts=("research",))
    elif w.research_queue == ():
        depth = 1 if profile(w).get("research") and w.country.get("research_status") else 2
        queued = [d for d in techs if d.args["tech"] != w.researching][:depth]
        for i, d in enumerate(queued):
            yield intent(gd, w, replace(d, kind="queue_research"), "科研", 195, key="queue:" + d.args["tech"],
                         requires=("queue:" + queued[0].args["tech"],) if i else ())
    for d in decrees.candidates(w, memory, authority_at_risk=f.authority_at_risk):
        name = d.args["decree"]
        relief = profile(w).get("decrees", {}).get(name, {}).get("only_famine")
        yield intent(gd, w, d, "法令", 320 if relief else 250 if d.kind == "remove_decree" else 70)
    for category, priority, actions in (
        ("机构", 85, institutions.candidates(w, facts=f)),
        ("并入", 25, expansion.candidates(w, facts=f)),
        ("私有化", 24, privatization.candidates(w)),
        ("公司", 25, companies.candidates(w)),
        ("消费税", 80 if profile(w).get("industrialization") else 60, consumption.candidates(w, facts=f)),
        ("贸易", 50, trade.candidates(w)),
        ("行政", 210, production.administration_candidates(gd, w, f)),
        ("生产", 280, production.construction_pm_candidates(gd, w, w.researched, facts=f, blocked=blocked)),
        ("生产", 35, production.candidates(gd, w, w.researched, memory.pm_offset, f)
         + production.logging_candidates(gd, w, w.researched, blocked=blocked)
         + production.university_candidates(gd, w, w.researched)
         + production.financial_candidates(gd, w, w.researched)),
    ):
        for d in actions:
            weight = priority
            if d.kind == "set_pm" and d.args.get("building") == construction.SECTOR:
                weight = max(priority, min(330, d.score))
            yield intent(gd, w, d, category, weight)
    for d in construction.candidates(gd, w, w.researched, w.costs, f):
        project = intent(gd, w, d, "建造", d.score)
        yield project
        # Small countries may have only one eligible state. Model successive
        # levels of short jobs, each dependent on the previous level.
        if d.args["building"] == construction.SECTOR and project.cost.points:
            levels = ceil(HORIZON * min(f.government_capacity, f.project_speed) / project.cost.points)
            prior = project
            for n in range(2, levels + f.queue_buffer + 1):
                prior = replace(project, key=f"{project.key}:{n}", requires=(prior.key,),
                                priority=project.priority / (1 + .03 * (n - 1) if f.queue_buffer else n))
                yield prior


def prepare(gd, world: WorldSnapshot, memory, *, urgent=False) -> ExecutionPlan:
    previous = memory.previous or next((r for r in reversed(memory.history)
                                        if r.get("date") != str(world.date)), None)
    f = derive(gd, world, previous)
    blocked = dict(memory.blocked)
    for opt in world.options:
        until = blocked.get("treaty-law:" + opt.key, 0)
        if until > f.month:
            spec = profile(world).get("diplomacy", {}).get("law_commitment", {})
            for partner in spec.get("partners", ()):
                key = f"commit:{partner}:{opt.key}"
                blocked[key] = max(until, blocked.get(key, 0))
    if memory.enacting and not f.enacting and memory.enacting not in {l.key for l in world.laws.values()}:
        blocked[memory.enacting] = f.month + 24
    items, report = journal.prioritize(gd, world, f, memory,
                                      list(policies(gd, world, f, memory, blocked, urgent)), urgent=urgent)
    plan = coordinate(gd, world, f, items, blocked)
    plan.ledger["journal"] = journal.finalize(report, plan)
    if world.events:
        plan.interrupt = "event"
    return plan
