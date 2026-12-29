"""决策动作的分派与结果审计，不负责策略选择或改变执行顺序。"""

from __future__ import annotations

from typing import Any
from collections import Counter
from copy import copy
from dataclasses import replace

from agent import gamedata, observe, readback
from agent.bridge import BridgeError, GameError, PLAYER
from agent.coverage import Coverage
from agent.strategy import defense, diplomacy, institutions, petitions, politics, recognition, subsidies, trade_reform
from agent.strategy.facts import Treasury
from agent.strategy.allocation import Ledger, queue_identity
from agent.treaties import EmbassyRequests, LawCommitments

from agent.actions import ActionResult, Actions, ActionStatus
from agent.observe import Snapshot
from agent.strategy.config import Decision


class ExecutionUncertain(RuntimeError):
    """动作已发送但未核验；暂停本批执行，交由会话恢复流程核对。"""

    def __init__(self, result: ActionResult) -> None:
        self.result = result
        super().__init__(f"动作结果未确认，停止后续动作并等待核对：{result}")


def dispatch(a: Actions, d: Decision, snap: Snapshot) -> ActionResult:
    """Dispatch only a validated, relocated decision."""
    x = d.args
    if d.kind == "set_tax":
        return a.set_tax(x["level"])
    if d.kind == "set_institution":
        return a.set_institution(x["institution"], x["level"])
    if d.kind == "set_decree":
        return a.set_decree(x["state"], x["decree"])
    if d.kind == "remove_decree":
        return a.remove_decree(x["state"], x["decree"])
    if d.kind == "state_action":
        return a.state_action(x["state"], x["cmd"])
    if d.kind == "research":
        return a.research(x["tech"])
    if d.kind == "queue_research":
        return a.queue_research(x["tech"])
    if d.kind == "privatize":
        return a.building_action(x["state"], x["building"], "TogglePrivatization")
    if d.kind == "company":
        return a.company(x["key"], x.get("create", True))
    if d.kind == "trade_policy":
        return a.set_trade_policy(x["goods"], x["side"], x["policy"])
    if d.kind == "subsidy":
        return a.building_action(x["state"], x["building"],
                                "ToggleSubsidiesOn" if x["on"] else "ToggleSubsidiesOff")
    if d.kind == "toggle_consumption_tax":
        return a.toggle_consumption_tax(x["goods"], x.get("on"))
    if d.kind == "enact_law":
        return a.enact_law(x["law"], snap)
    if d.kind == "reform_government":
        if x.get("emergency_cabinet"):
            return a.reform_government(x["members"], expected_names=x["names"])
        return a.reform_government(x["members"])
    if d.kind == "build":
        return a.build(x["state"], x["building"], snap)
    if d.kind == "set_pm":
        return a.set_pm(x["state"], x["building"], x["pm"], snap, x.get("acceptable"))
    if d.kind in ("pause", "resume"):
        return a.country_command("PauseConstruction" if d.kind == "pause" else "ResumeConstruction")
    if d.kind == "set_wage":
        return a.set_wage(x["which"], x["level"])
    if d.kind == "event":
        return a.choose_event_option(x["event_id"], x["option"])
    if d.kind == "proposal":
        matches = [p for p in a.proposals() if all(p.get(k) == x[k] for k in ("name", "actor", "kind"))]
        if len(matches) != 1 or diplomacy.accept_proposal(matches[0], snap) != x["accept"]:
            return blocked(d, "提议不唯一或条款已改变")
        return a.answer_proposal(matches[0]["index"], x["accept"])
    if d.kind in ("subject", "diplomacy"):
        tag = x["country"]
        spec = defense.config(snap)
        if tag in spec.get("frontier_subjects", ()):
            if (d.kind != "diplomacy" or tag not in diplomacy.frontier_partners(snap)
                    or x["action"] not in ("increase_relations", "improve_relations")):
                return blocked(d, "边疆属国只允许改善关系")
            try:
                path = [(a.country_ref(tag), 0)]
                if (a.b.read("[Country.GetTagName]", path) != tag
                        or a.b.read(f"[Country.IsSubjectOf({PLAYER}.Self)]", path) != "1"):
                    return blocked(d, "目标国家或附属关系已变化")
                relation = observe._f(a.b.read(f"[{PLAYER}.GetRelationsWith(Country.Self)|2]", path))
                action = _unique(a.diplomatic_actions(tag), action=x["action"])
            except (ValueError, GameError):
                return blocked(d, "无法重新核实边疆属国")
            if (relation is None or relation >= 50 or not action or action.get("valid") is not True
                    or action.get("active") is not False
                    or (snap.country.get("influence") or 0) < 300 + spec["frontier_influence_reserve"]):
                return blocked(d, "关系、外交行动或影响力余量已变化")
        return a.diplomatic_action(x["country"], x["action"])
    if d.kind == "movement":
        current = _unique(a.movements(), name=x["name"])
        if not current or current["bolstered"] == x.get("on", True) or current["suppressed"]:
            return blocked(d, "运动状态已改变")
        return a.toggle_movement(x["name"], "Bolstering")
    if d.kind == "bloc":
        names = a.bloc().get("principles", [])
        return a.upgrade_principle(names.index(x["name"])) if names.count(x["name"]) == 1 else blocked(d, "原则不唯一")
    if d.kind in ("journal", "decision"):
        j = a.journal()
        if d.kind == "journal":
            uid = x.get("instance_id")
            rows = [e for e in j.get("journal_entries", ()) if e["key"] == x["entry"]
                    and (not uid or str(e.get("instance_id")) == str(uid))]
            if (j.get("complete", True) and len(rows) == 1 and
                    sum(b["name"] == x["button"] and bool(b.get("possible")) for b in rows[0].get("buttons", [])) == 1):
                return a.press_button(x["entry"], x["button"], str(uid) if uid else "")
        elif any(v["name"] == x["decision"] and v.get("possible") for v in j.get("decisions", [])):
            return a.take_decision(x["decision"])
        return blocked(d, "日志按钮或决议不可用")
    if d.kind == "stop_enacting":
        return a.stop_enacting()
    if d.kind == "repeal_amendment":
        if snap.country.get("law_enactment") or a.wars():
            return blocked(d, "战时或已有立法正在推行")
        return a.repeal_amendment(x["amendment"])
    if d.kind in ("disband", "recruit", "conscripts"):
        return military(a, d)
    if d.kind in ("mobilize", "demobilize", "raise_conscripts", "commander_order", "recruit_commander",
                  "defend_invasion", "white_peace", "upgrade_army"):
        return defend(a, d, snap)
    raise ValueError(f"不认识的决策 {d.kind}")


def record_outcome(mem: Any, kind: str, result: ActionResult,
                   results: list[ActionResult]) -> None:
    """所有已尝试候选均入结果，包括财政守卫阻挡。

    所有领域都按 ActionStatus 统计。
    """
    mem.tally(result, kind)
    results.append(result)


def blocked(d, text):
    return ActionResult(False, str(d), text, status=ActionStatus.BLOCKED)


def military(a, d):
    x = d.args
    if a.wars() or any(p.get("targeted") is not False for p in a.plays()):
        return blocked(d, "战争期间不调整和平编制")
    rows = [r for r in observe.army_entries(a.b) if r["name"] == x["name"]]
    formations = {r["formation"] for r in rows}
    if len(formations) != 1:
        return blocked(d, "无法唯一定位编队")
    fi = formations.pop()
    if d.kind == "conscripts":
        return a.recruit_conscripts(fi, "combat_unit_type_irregular_infantry", x["count"])
    if d.kind == "recruit":
        return a.queue_military_construction(x["state"], x["building"], fi, "combat_unit_type_cannon_artillery")
    field = "expected_regular" if x["regular"] else "expected_conscripts"
    matches = [r for r in rows if r["type"] == x["type"] and r["group"] == x["group"]]
    if len(matches) != 1 or matches[0][field] != x["expected"]:
        return blocked(d, "编队条目变化")
    path = [(f"{observe.PLAYER_MUT}.GetMilitaryFormationsArmy", fi),
            ("MilitaryFormation.GetCombatUnitEntries", matches[0]["entry"])]
    cmd = "GetDisbandUnitTypeRegularCommand" if x["regular"] else "GetDisbandUnitTypeConscriptCommand"
    probe = "GetExpectedNumRegulars" if x["regular"] else "GetMaxConscripts"
    return a.command(f"MilitaryFormation.{cmd}(MilitaryFormationUnitEntry.GetUnitType.Self)",
                     f"MilitaryFormation.{probe}", path=path, probe_path=path[:1], name=d.why)


def _unique(rows, **attrs):
    items = [row for row in rows if all(row.get(key) == value for key, value in attrs.items())]
    return items[0] if len(items) == 1 else None


def defend(a, d, snap):
    """Do not reuse a snapshot list index when dispatching military orders."""
    k, x = d.kind, d.args
    tag = snap.country["tag"]
    wars, plays = a.wars(), a.plays()
    threat = any(defense.target(play, tag) for play in plays)
    if k == "white_peace":
        spec = defense.config(snap)

        def verify(current, index):
            row = current[index]
            if (row.get("name") != x["war"] or row.get("proposer") != x.get("proposer")
                    or defense.peace_command(row, tag, spec) != x["command"]):
                return False
            if not row.get("confirmed_loss"):
                return not x.get("loss_evidence")
            return (len(current) == 1 and x.get("loss_evidence") == defense.loss_evidence(row)
                    and sorted(x.get("losses", ())) == sorted(row["losses"])
                    and all(i.get("ended") is True for i in a.invasions(index)))

        war = _unique(wars, name=x["war"])
        if not war or not verify(wars, wars.index(war)):
            return blocked(d, "和约、战争目标或提议方有变化")
        if x["command"] == "accept":
            return a.accept_peace(war["index"], verify=verify)
        return a.peace(war["index"], x["command"], verify=verify)
    if k == "recruit_commander":
        danger = bool(wars or threat)
        choice = defense.recruit_choice(snap, a.formations(), a.commanders(), a.commanders(offers=True), danger)
        if not choice or choice[0] != x:
            return blocked(d, "编队、将领名单、军衔或官僚预算变化")

        def assigned():
            formations, roster = a.formations(), a.commanders()
            if defense.commander_assigned(x, tag, formations, roster):
                return True
            unchanged = defense.recruit_choice(snap, formations, roster, a.commanders(offers=True), danger)
            return False if unchanged == choice else None

        result = a.recruit_commander(choice[1], formation=choice[2], verify=assigned)
        if result.status == ActionStatus.UNKNOWN:
            result.detail += f"，未确认{x['name']}以{x['rank']}编入{x['formation']}"
        return result
    if k == "commander_order":
        if not wars:
            return blocked(d, "战争已经结束")
        commander = _unique(a.commander_orders(), name=x["name"])
        if (not commander or commander.get("formation") != x["formation"]
                or commander.get("pending") or x["order"] not in commander["choices"]):
            return blocked(d, "将领或可用命令已变化")
        unit = _unique(a.formations(), name=x["formation"], tag=tag)
        if not unit or not defense.combat_ready(unit) or unit.get("in_battle") or unit.get("traveling"):
            return blocked(d, "编队已交战、行军或未完成动员")
        if x.get("front"):
            if (len(wars) != 1 or wars[0].get("name") != x.get("war") or commander.get("front") != x["front"]
                    or not defense.may_counter(wars[0], defense.config(snap), tag, commander, unit)
                    or any(i.get("ended") is not True for i in a.invasions(wars[0]["index"]))):
                return blocked(d, "反击前线、优势或战争目标变化")
        return a.commander_action(commander["index"], "Order", target=commander["choices"][x["order"]])
    unit = _unique(a.formations(), name=x["name"], tag=tag)
    if not unit:
        return blocked(d, "编队无法唯一定位")
    if k == "defend_invasion":
        war = _unique(wars, name=x["war"])
        if not war or not defense.deployable(unit):
            return blocked(d, "战争或动员状态已改变")
        invasion = _unique(a.invasions(war["index"]), invader=x["invader"], state=x["state"])
        if (not invasion or not invasion.get("targeted") or invasion.get("ended") is not False
                or invasion.get("defenders") is None or unit["name"] in invasion["defenders"]
                or sorted(invasion["defenders"]) != x.get("roster", [])
                or unit["name"] in invasion.get("assigned", ())
                or unit["name"] not in invasion.get("eligible", ())):
            return blocked(d, "入侵状态或可调兵力已变化")
        return a.invasion_action(war["index"], invasion["index"], "DeployArmyToDefend", unit["index"])
    if k == "upgrade_army" and not wars and not threat:
        row = _unique(observe.army_entries(a.b), name=x["name"], type=x["type"], group="infantry")
        if (not row or not row.get("can_upgrade") or row.get("upgrading") is not False
                or row["formation"] != unit["index"]
                or row["regular"] != x["units"] or row["expected_regular"] != x["units"]
                or not defense.arms_available(observe.prices(a.b), x["inputs"], defense.config(snap)["arms_ratio"])):
            return blocked(d, "兵种人数、升级条件或军需供应变化")
        return a.unit_entry_action(unit["index"], row["entry"], "UpgradeRegular")
    if k == "demobilize" and not wars and not threat and unit.get("can_demobilize") and defense.combat_ready(unit):
        return a.formation_action(unit["index"], "Demobilize")
    if (k == "mobilize" and (wars or threat) and defense.may_mobilize(unit)
            and unit.get("regular") == x["units"]):
        return a.formation_action(unit["index"], "Mobilize")
    if (k == "raise_conscripts" and wars and unit.get("can_raise") and unit.get("raised") is False
            and unit.get("conscripts") == x["units"] and defense.combat_ready(unit)):
        return a.formation_action(unit["index"], "RaiseConscripts")
    return blocked(d, "军事行动的前置条件已改变")


def refresh(b, world, item):
    """Resolve paths from current IDs. Never dispatch through the immutable DTO's old paths."""
    name, country, tax, tech, date = observe.country(b)
    if date != world.date or country.get("tag") != world.country.get("tag"):
        raise ValueError("日期或国家已改变")
    snap = Snapshot(date, name, country, tax, tech, world.laws, world.prices, world.states)
    k, x = item.kind, item.args
    if Treasury.read(country).hazard:
        raise ValueError("执行前财政风险或观测异常")
    if k == "set_tax" and tax not in (world.tax_level, x["level"]):
        raise ValueError("税级已改变")
    if k == "remove_decree":
        states = [s for s in observe.states(b, with_buildings=False) if s.id == x["state"]]
        prior = world.state(x["state"])
        if len(states) != 1 or prior is None or list(prior.decrees).count(x["decree"]) != 1:
            raise ValueError("撤销法令的州或法令无法唯一定位")
        current = states[0]
        if (current.famine != prior.famine or current.incorporated != prior.incorporated
                or current.infrastructure != prior.infrastructure
                or current.infrastructure_usage != prior.infrastructure_usage
                or sorted(Actions(b)._decrees(current.path)) != sorted(prior.decrees)):
            raise ValueError("州或法令情况已经改变，等待重新评估")
    if k in ("build", "set_pm", "privatize", "subsidy"):
        rows = [s for s in observe.states(b, with_buildings=False) if s.id == x["state"]]
        if len(rows) != 1:
            raise ValueError("州无法唯一定位")
        state = rows[0]
        observe.buildings(b, state)
        row = state.buildings.get(x["building"])
        if not row or (k == "build" and not row.can_queue):
            raise ValueError("建筑已不可用")
        if k == "privatize" and (row.can_privatize or not row.can_toggle_privatization):
            raise ValueError("私有化状态已改变")
        snap.states = [state if s.id == state.id else s for s in world.states]
        if k == "subsidy" and x["on"]:
            price = subsidies.weekly_reservation(snap, item.decision)
            if price is None or price > item.cost.weekly:
                raise ValueError("补贴压力报价上升或未知")
    if k == "set_institution":
        snap.institution_details = observe.institution_details(b)
        cost = institutions.reservation(snap, item.decision)
        if cost and (item.cost.bureaucracy is None or cost > item.cost.bureaucracy):
            raise ValueError("机构官僚报价上升")
    if k in ("enact_law", "law_commitment"):
        snap.laws = observe.laws(b)
        old = next(o for o in world.options if o.key == x["law"])
        options = observe.law_options(b, snap.laws, [(old.group, old.key)])
        committed = any(r.get("law") == x["law"] and r.get("status") in ("active", "frozen", "at_risk", "unfulfilled")
                        for r in world.commitments)
        quote = trade_reform.estimate(snap, x["law"], committed=committed, petition=item.source in petitions.ENTRIES,
                                      pending_weekly=item.cost.weekly or 0.)
        if quote and not quote.allowed:
            raise ValueError(quote.reason)
        if (not options or country.get("law_enactment") or politics.institution_block(snap, options[0])
                or any(getattr(old, field) != getattr(options[0], field)
                       for field in ("valid", "success", "stall", "advance", "stance", "projected_approval"))
                or set(old.radicalizers) != set(options[0].radicalizers)):
            raise ValueError("立法可行性已变化")
    if k == "stop_enacting":
        progress = country.get("law_enactment") or {}
        if progress.get("law") != x["law"] or not politics.should_stop(progress):
            raise ValueError("当前立法或止损条件已改变")
    if k == "reform_government":
        igs = observe.interest_groups(b)
        if x.get("emergency_cabinet"):
            def members(groups):
                return {g.name: (g.in_gov, g.marginal, g.party, g.insurrectionary, g.approval, g.clout)
                        for g in groups}
            if (country.get("legitimacy") != world.country.get("legitimacy") or country.get("law_enactment")
                    or country.get("conflict") or country.get("fragile_unity") != world.country.get("fragile_unity")
                    or country.get("ruler_ig") != world.country.get("ruler_ig")
                    or len(members(igs)) != len(igs) or members(igs) != members(world.igs)
                    or any(g.in_gov and g.name not in x["names"] for g in igs)
                    or any(g.name in x["names"] and (g.insurrectionary is not False or g.party is None)
                           for g in igs)):
                raise ValueError("改组前执政集团、党派或政治风险变动，等待重新评估")
        indices = [ig.index for ig in igs if ig.name in x["names"]]
        if len(indices) != len(x["names"]):
            raise ValueError("利益集团无法重定位")
        item = replace(item, decision=replace(item.decision, args={**x, "members": indices}))
    return snap, item


def send(a, item, live, ledger):
    d, x = item.decision, item.args
    if item.kind == "request_embassy":
        rules = recognition.policy(live)
        if not rules or x.get("days") != rules["binding_days"] or not x.get("instance"):
            return blocked(d, "使馆请求依据缺失")
        def approve_embassy(amount):
            _, c, _, _, date = observe.country(a.b)
            if (amount != 0 or date != live.date or c.get("tag") != live.country.get("tag")
                    or c.get("rank") not in (1, 3, 5) or c.get("conflict") is not False
                    or Treasury.read(c).emergency):
                return False
            active = [r for r in a.journal_index() if r["key"] == recognition.ENTRY]
            if len(active) != 1 or active[0].get("instance_id") != x["instance"]:
                return False
            count = a.embassy_count(c["tag"])
            if count is None or count >= rules["max_active"]:
                return False
            path = [(a.country_ref(x["partner"]), 0)]
            relation = observe._f(a.b.read(f"[{PLAYER}.GetRelationsWith(Country.Self)|2]", path))
            return relation is not None and relation >= rules["minimum_relations"]
        return EmbassyRequests(a.b).propose(x["partner"], 0, approve_embassy, binding_days=x["days"])
    if item.kind == "treaty_cleanup":
        result = LawCommitments(a.b).retire_completed({l.key for l in observe.laws(a.b).values()}, x["name"])
        return result or blocked(d, "绑定期或退出条件已变化")
    if item.kind == "law_commitment":
        service = LawCommitments(a.b)
        if any(r["status"] == "pending" or r["law"] == x["law"] for r in service.records()):
            return blocked(d, "已有相同或待确认承诺")
        def approve(weekly):
            _, c, _, _, date = observe.country(a.b)
            return (date == live.date and 0 <= weekly <= item.cost.weekly and
                    Treasury.read(c).covers(ledger.entries[-1]["cumulative_weekly"], ledger.spent.cash))
        result = service.propose(x["partner"], x["law"], item.cost.weekly, approve, x["days"])
        return result
    return dispatch(a, d, live)


def _check_expansion(a, world, live, item, ledger):
    """Recheck current private demand and sector costs before sending an expansion."""
    from agent.strategy import growth, materials
    from agent.strategy.intents import intent

    c = live.country
    queue = a.construction_queue(private=True)
    speed = growth.paid_queue_speed(queue, c.get("queue_private"), c.get("private_construction_used"))
    if speed is None:
        raise ValueError("私人项目、实付点数或候补队列无法复核")
    state = item.args["state"]
    row = live.state(state).buildings[materials.SECTOR]
    before = world.state(state).buildings[materials.SECTOR]
    gd = ledger.gd
    frame = materials.frame(gd, before)
    methods = tuple(a._pms(row.path))
    if frame not in before.current_pms or frame not in methods:
        raise ValueError("扩容前生产方式变化或无法核实")
    row.current_pms = methods
    # A change of queue mix may reduce the usable peak even with identical
    # aggregate expenditure. Require room for both pending and proposed work.
    gain = growth.capacity_gain(gd, row, item.args.get("pm")) * ledger.multiplier
    capacity = ledger.facts.funding.current + ledger.pending_capacity + gain
    if speed * len(queue) * ledger.finance["private_slot_use"] + ledger.facts.government_capacity + .05 < capacity:
        raise ValueError("私人可承接的施工量下降")
    live.prices = observe.prices(a.b)
    target = item.args.get("pm") or frame
    inputs = gd.pms[target]["inputs"].keys() | gd.pms[frame]["inputs"].keys()
    if any(not growth.valid(live.prices.get(g, {}).get("price")) or live.prices[g]["price"] <= 0 for g in inputs):
        raise ValueError("扩容材料价格无法复核")
    if item.kind == "set_pm":
        quote = intent(gd, live, item.decision, item.category, item.priority)
        if quote.cost.weekly > item.cost.weekly + .01:
            raise ValueError("整州切换框架的材料周成本已上升")


def execute(b, plan, world, mem, note):
    """Reserve against the same ledger, commit only confirmed writes."""
    a = Coverage(b)
    ledger = Ledger(gamedata.get(), world, plan.facts)
    initial = Counter(queue_identity(row, world) for row in world.government_queue or ())
    sent = Counter()
    results = []
    for item in plan.approved:
        try:
            live, item = refresh(b, world, item)
            if (ledger.backlog and item.kind in ("build", "set_pm")
                    and item.args.get("building") == "building_construction_sector"):
                _check_expansion(a, world, live, item, ledger)
            if item.cost.points or item.kind == "resume":
                queue = Counter(queue_identity(row, world) for row in a.construction_queue())
                # Readback can lag. Unseen successes remain in the ledger.
                if initial - queue or queue - initial - sent:
                    raise ValueError("政府队列发生外部变化")
                if item.cost.points and live.country.get("construction_paused"):
                    raise ValueError("政府建造仍暂停")
            trial = copy(ledger)
            for key in ("entries", "work", "committed", "conflicts", "demand", "changed_frames", "expanded_states"):
                setattr(trial, key, getattr(ledger, key).copy())
            reason = trial.admit(item, live)
        except (ValueError, GameError, BridgeError) as exc:
            reason = "observation", str(exc)
        if reason:
            result = blocked(item.decision, reason[1])
        else:
            try:
                result = send(a, item, live, trial)
            except (BridgeError, GameError) as exc:
                result = ActionResult(False, item.key, str(exc), status=ActionStatus.UNKNOWN)
        recovered = False
        if result.status == ActionStatus.UNKNOWN:
            mem.unconfirmed = readback.evidence(item, live)
            if b is not None:
                result = readback.verify(a, mem.unconfirmed, result)
                if result.status == ActionStatus.APPLIED:
                    recovered = True
                    mem.unconfirmed = None
        mem.action_log.append(dict(date=str(world.date), id=item.key, kind=item.kind, status=result.status.value,
                                   args=observe.plain_data(item.args), detail=result.detail[:350],
                                   reason=item.decision.why, action=result.action, recovered=recovered))
        record_outcome(mem, item.kind, result, results)
        note(f"    {result} ← {item.decision.why}")
        if result.status == ActionStatus.UNKNOWN:
            raise ExecutionUncertain(result)
        mem.remember(item, result, plan.facts.month)
        if result.status == ActionStatus.APPLIED:
            ledger = trial
            if item.cost.points:
                sent[item.args["state"], item.args["building"]] += 1
        elif result.status == ActionStatus.NOOP:
            ledger.committed.add(item.key)
        if item.kind in ("pause", "event") and not result.ok:
            raise RuntimeError(f"紧急动作未核验，停止推进 {result}")
    return results
