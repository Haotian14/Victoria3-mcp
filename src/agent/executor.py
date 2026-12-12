"""决策动作的分派与结果审计，不负责策略选择或改变执行顺序。"""

from __future__ import annotations

from typing import Any
from collections import Counter
from copy import copy
from dataclasses import replace

from agent import gamedata, observe
from agent.bridge import BridgeError, GameError
from agent.coverage import Coverage
from agent.strategy import institutions, politics, subsidies
from agent.strategy.facts import Treasury
from agent.strategy.allocation import Ledger, queue_identity
from agent.treaties import LawCommitments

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
        matches = [p["index"] for p in a.proposals() if all(p.get(k) == x[k] for k in ("name", "actor", "kind"))]
        return a.answer_proposal(matches[0], x["accept"]) if len(matches) == 1 else blocked(d, "提议不唯一")
    if d.kind in ("subject", "diplomacy"):
        return a.diplomatic_action(x["country"], x["action"])
    if d.kind == "movement":
        current = next((m for m in a.movements() if m["name"] == x["name"]), None)
        if not current or current["bolstered"] or current["suppressed"]:
            return blocked(d, "运动状态已改变")
        return a.toggle_movement(x["name"], "Bolstering")
    if d.kind == "bloc":
        names = a.bloc().get("principles", [])
        return a.upgrade_principle(names.index(x["name"])) if names.count(x["name"]) == 1 else blocked(d, "原则不唯一")
    if d.kind in ("journal", "decision"):
        j = a.journal()
        if d.kind == "journal":
            for entry in j.get("journal_entries", []):
                if entry["key"] == x["entry"] and any(b["name"] == x["button"] and b.get("possible")
                                                       for b in entry.get("buttons", [])):
                    return a.press_button(x["entry"], x["button"])
        elif any(v["name"] == x["decision"] and v.get("possible") for v in j.get("decisions", [])):
            return a.take_decision(x["decision"])
        return blocked(d, "日志按钮或决议不可用")
    if d.kind == "stop_enacting":
        return a.stop_enacting()
    if d.kind in ("disband", "recruit", "conscripts"):
        return military(a, d)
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
    if a.wars():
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
        if (not options or country.get("law_enactment") or politics.institution_block(snap, options[0])
                or any(getattr(old, field) != getattr(options[0], field)
                       for field in ("valid", "success", "stall", "advance", "stance"))):
            raise ValueError("立法可行性已变化")
    if k == "stop_enacting":
        progress = country.get("law_enactment") or {}
        if progress.get("law") != x["law"] or not politics.should_stop(progress):
            raise ValueError("当前立法或止损条件已改变")
    if k == "reform_government":
        igs = observe.interest_groups(b)
        indices = [ig.index for ig in igs if ig.name in x["names"]]
        if len(indices) != len(x["names"]):
            raise ValueError("利益集团无法重定位")
        item = replace(item, decision=replace(item.decision, args={**x, "members": indices}))
    return snap, item


def send(a, item, live, ledger):
    d, x = item.decision, item.args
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
            if item.cost.points or item.kind == "resume":
                queue = Counter(queue_identity(row, world) for row in a.construction_queue())
                # Readback can lag. Unseen successes remain in the ledger.
                if initial - queue or queue - initial - sent:
                    raise ValueError("政府队列发生外部变化")
                if item.cost.points and live.country.get("construction_paused"):
                    raise ValueError("政府建造仍暂停")
            trial = copy(ledger)
            for key in ("entries", "work", "committed", "conflicts"):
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
