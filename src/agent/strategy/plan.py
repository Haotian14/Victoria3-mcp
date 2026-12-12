"""All policy outputs cross the same intent and resource boundary."""
from dataclasses import replace
from math import ceil

from agent.observe import WorldSnapshot
from agent.strategy import (budget, companies, config, construction, consumption, decrees,
                            events, expansion, institutions, operations, politics, privatization,
                            production, research, subsidies, trade)
from agent.strategy.allocation import Cost, ExecutionPlan, HORIZON, coordinate
from agent.strategy.config import Decision, profile
from agent.strategy.facts import derive, opens_institution
from agent.strategy.intents import intent


def legislation(gd, w, f, stall, blocked):
    active = {law.key for law in w.laws.values()}
    for r in w.commitments:
        if (r["law"] in active and r.get("simple_transfer") and r["status"] != "pending"
                and r.get("binding_days_left") == 0):
            yield intent(gd, w, Decision("treaty_cleanup", dict(name=r["name"], law=r["law"]), "义务完成"),
                         "外交", 200, conflicts=("treaty",), checks=("no_exit_penalty",))
    fallback = politics.fallback_ready(w, stall)
    allowed = politics.guard_fragile_unity([(o.group, o.key) for o in w.options], f.unity)
    options = [o for o in w.options if (o.group, o.key) in allowed]
    viable = [o for o in options if blocked.get(o.key, 0) <= f.month]
    reform = politics.reform(w, viable, f.enacting, fallback)
    if reform:
        reform.args["names"] = [i.name for i in w.igs if i.index in reform.args["members"]]
        yield intent(gd, w, reform, "改组", 220, key="reform", conflicts=("legislation",))
    if f.enacting:
        progress = w.country["law_enactment"]
        if ((progress.get("setbacks") or 0) >= 2 and (progress.get("stall") or 0) > .65
                and progress.get("success") is not None and progress["success"] < .03):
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
        bureaucracy = 0
        if opens_institution(w, opt):
            bureaucracy = abs(w.country.get("institution_level_cost") or 0) or None
        if opt.key == "law_interventionism":
            bureaucracy = f.reform_cost
        d.why += f"，受阻 {opt.stall:.0%}，集团净支持 {f.support[opt.key]:.0%}"
        yield intent(gd, w, d, "法律", 205 - rank, key=opt.key, conflicts=("legislation",),
                     cost=Cost(bureaucracy=bureaucracy), checks=("valid_law", "pass_chance"))
    target = politics.commitment_target(w, viable)
    if not target or any(r["law"] == target.key or r["status"] == "pending" for r in w.commitments):
        return
    spec = profile(w)["diplomacy"]["law_commitment"]
    projected = politics.pass_chance(replace(target, success=target.success + .05))
    for partner in spec["partners"]:
        d = Decision("law_commitment", dict(partner=partner, law=target.key, days=spec["binding_days"]),
                     f"预计承诺后通过率 {projected:.0%}")
        yield intent(gd, w, d, "条约", 180, key=f"commit:{partner}:{target.key}",
                     conflicts=("legislation", "treaty"), cost=Cost(weekly=spec["max_weekly_transfer"]),
                     blocked="承诺后仍高风险" if projected < .20 or target.stall >= .55 else "",
                     checks=("no_existing_commitment", "acceptable_transfer"))


def policies(gd, w, f, memory, blocked, urgent):
    if w.events:
        ev = w.events[0]
        idx = events.pick(ev, w.country.get("tag", ""), w, f.unity)
        option = next((o for o in ev["options"] if o["option"] == idx), {})
        cost = events.option_cost(option)
        yield intent(gd, w, Decision("event", dict(event_id=ev["id"], option=idx), ev["title"]),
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
    if urgent:
        return
    tax = budget.decide(w, f)
    if tax:
        yield intent(gd, w, tax, "税率", 250, key="tax")
    yield from legislation(gd, w, f, memory.law_stall, blocked)
    for d in operations.foreign(w, memory.diplo_offset):
        exclusive = (d.kind,) if d.kind != "proposal" else ()
        yield intent(gd, w, d, "外交", 32 + d.score, conflicts=exclusive)
    for d in operations.military(w):
        yield intent(gd, w, d, "军事", 240 if d.kind == "disband" else 30)
    for d in operations.journal(w):
        yield intent(gd, w, d, "日志", 80, conflicts=("journal",))
    techs = research.candidates(gd, w.researched, None, config.tech_priority(w), config.tech_blacklist(w))
    if not w.researching:
        for d in techs:
            yield intent(gd, w, d, "科研", 200, conflicts=("research",))
    elif w.research_queue == ():
        queued = [d for d in techs if d.args["tech"] != w.researching][:2]
        for i, d in enumerate(queued):
            yield intent(gd, w, replace(d, kind="queue_research"), "科研", 195, key="queue:" + d.args["tech"],
                         requires=("queue:" + queued[0].args["tech"],) if i else ())
    for category, priority, actions in (
        ("机构", 85, institutions.candidates(w, facts=f)),
        ("法令", 70, decrees.candidates(w)),
        ("并入", 25, expansion.candidates(w, facts=f)),
        ("私有化", 24, privatization.candidates(w)),
        ("公司", 25, companies.candidates(w)),
        ("消费税", 60, consumption.candidates(w, facts=f)),
        ("贸易", 50, trade.candidates(w)),
        ("生产", 35, production.candidates(gd, w, w.researched, memory.pm_offset, f)
         + production.logging_candidates(gd, w, w.researched)
         + production.university_candidates(gd, w, w.researched)
         + production.financial_candidates(gd, w, w.researched)
         + production.construction_pm_candidates(gd, w, w.researched)),
    ):
        for d in actions:
            yield intent(gd, w, d, category, priority)
    for d in construction.candidates(gd, w, w.researched, w.costs, f):
        project = intent(gd, w, d, "建造", d.score)
        yield project
        # Small countries may have only one eligible state. Model successive
        # levels of short jobs, each dependent on the previous level.
        if d.args["building"] == construction.SECTOR and project.cost.points:
            levels = ceil(HORIZON * min(f.government_capacity, f.project_speed) / project.cost.points)
            prior = project
            for n in range(2, levels + 1):
                prior = replace(project, key=f"{project.key}:{n}", requires=(prior.key,),
                                priority=project.priority / n)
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
    plan = coordinate(gd, world, f, policies(gd, world, f, memory, blocked, urgent), blocked)
    if world.events:
        plan.interrupt = "event"
    return plan
