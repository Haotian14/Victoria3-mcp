"""Qing crisis warnings and harm reduction using live, admitted policy candidates."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date as calendar_date
import re

from agent.game import Date
from agent.strategy import qing
from agent.strategy.facts import amount
from agent.strategy.journal_conditions import number, text
from agent.strategy.journal_tracker import gap


STAPLES = {
    "grain": ("谷物", {"building_rice_farm", "building_millet_farm", "building_wheat_farm",
                       "building_maize_farm", "building_rye_farm"}),
    "fish": ("鱼类", {"building_fishing_wharf"}),
    "meat": ("肉类", {"building_livestock_ranch"}),
    "fruit": ("水果", {"building_banana_plantation", "building_fruit_plantation"}),
    "groceries": ("杂货", {"building_food_industry"}),
    "clothes": ("衣物", {"building_textile_mill"}),
    "furniture": ("家具", {"building_furniture_manufactory"}),
    "wood": ("木材", {"building_logging_camp"}),
}


def unity_checks(entry):
    """A full bar is a safety margin, not proof of these three historical outcomes."""
    labels = {"boxer_victory": "成功结束义和团运动", "recognized": "不再是未受认可国家",
              "abolition": "成功完成消灭君主制日志条目"}
    for path in entry.get("outcomes") or ():
        line = text(path.get("conditions"), 500)
        if path.get("timeout") or not line.startswith("完成条件"):
            continue
        tests = {}
        for key, phrase in labels.items():
            hit = re.search(r"([（(]\*[）)]|X)\s*" + phrase, line)
            if hit:
                tests[key] = hit[1] != "X"
        if len(tests) == len(labels):
            return tests
    return None


def homeland_condition(entry):
    """Use the aggregate completion check, never infer ethnic borders from lost states."""
    for path in entry.get("outcomes") or ():
        if path.get("timeout") or path.get("historical"):
            continue
        line = text(path.get("conditions"), 500)
        match = re.search(r"([（(]\*[）)]|X)\s*拥有所有汉本土[，,]?并且没有汉本土是分属地区", line)
        if match:
            return match[1] != "X"
    return None


def _boxer_outcome(case, ref=None):
    if not isinstance(case, Mapping) or case.get("key") != qing.BOXER:
        return None
    event, identifier = case.get("outcome_event"), ref or case.get("id")
    if (not isinstance(event, Mapping) or not identifier
            or event.get("key") not in ("boxer_rebellion_events.2", "boxer_rebellion_events.3")):
        return None
    try:
        day = Date.parse(str(event.get("date")))
        calendar_date(day.year, day.month, day.day)
    except ValueError:
        return None
    return dict(key=qing.BOXER, id=identifier, outcome_event=dict(key=event["key"], date=str(day)))


def closed_boxer(saved):
    """Keep only the last dated outcome needed by the recovery policy."""
    cases = saved.get("closed") or ()
    if not isinstance(cases, (list, tuple)):
        cases = ()
    for case in (*reversed(cases), saved.get("boxer_outcome")):
        if result := _boxer_outcome(case):
            return result
    return None


def _last_outcome(world, memory, entry):
    for event in world.events:
        if event.get("key") in ("boxer_rebellion_events.2", "boxer_rebellion_events.3"):
            return event["key"], str(world.date)
    saved = getattr(memory, "journal", {}) or {}
    active = saved.get("active") or {}
    # Active cases use their dictionary key as ID. Closed cases carry it
    # inside the row. Ignore unrelated, malformed or later-branch data.
    for ref, case in (*active.items(), (None, closed_boxer(saved))):
        signal = _boxer_outcome(case, ref)
        if not signal or entry and entry[1]["id"] != signal["id"]:
            continue
        event = signal["outcome_event"]
        if Date.parse(event["date"]) <= world.date:
            return event["key"], event["date"]
    return None, None


def warning(world, memory, rows):
    """Keep observed activation, risk proxies, deadline and aftermath distinct."""
    if world.country.get("tag") != "CHI":
        return None
    entry = next(((raw, row) for raw, _, row, _ in rows
                  if row["key"] == qing.BOXER and raw.get("active") is not False), None)
    learned = qing.PAN in world.researched
    studying = world.researching == qing.PAN or qing.PAN in (world.research_queue or ())
    share = qing.radical_share(world)
    high = share is not None and share >= .10
    last, outcome_day = _last_outcome(world, memory, entry)
    if last:
        if (last != "boxer_rebellion_events.3" or not high or
                not 0 <= world.date.months_since(Date.parse(outcome_day)) < 12):
            return None
        phase = "recovery"
    elif entry:
        phase = "active"
    elif (learned or studying or "nationalism" in world.researched) and high:
        # The inactive visibility rule uses nationalism. Activation requires
        # pan-nationalism, Han radical fraction >= .10 and incomplete ownership.
        phase = "exposed" if learned else "researching" if studying else "precaution"
    else:
        return None
    old = (getattr(memory, "journal", {}) or {}).get("boxer_monitor") or {}
    previous = old.get("national_share")
    if old.get("date") == str(world.date):
        previous = old.get("previous_share")
    delta = share - previous if share is not None and previous is not None else None
    return dict(date=str(world.date), phase=phase, national_share=share, previous_share=previous,
                change=delta, pan_nationalism=learned if world.researched else None, studying=studying,
                han_radical_share=None, owns_all_han_homelands=homeland_condition(entry[0]) if entry else None,
                days_left=entry[1]["days_left"] if entry else None, outcome_date=outcome_day)


def _pressures(world):
    pressures = {}
    for good in STAPLES:
        market = world.prices.get(good, {})
        price, base, buy, sell = (number(market.get(k)) for k in ("price", "base", "buy", "sell"))
        if not price or not base or buy is None or sell is None or min(price, base, buy, sell) < 0:
            continue
        ratio = price / base
        if ratio >= (1.10 if good == "grain" else 1.15) and buy > sell:
            pressures[good] = round(ratio, 4)
    return pressures


def _project(world, facts, items, blocked, pressures):
    """Promote only an existing, economically justified project, not a second build order."""
    if facts.treasury.emergency or world.wars or world.threatened:
        return None
    matches = []
    for item in items:
        if (item.kind != "build" or item.blocked or blocked.get(item.key, 0) > facts.month
                or item.priority <= 0 or not item.cost.points):
            continue
        key = item.args.get("building")
        good = next((g for g in pressures if key in STAPLES[g][1]), None)
        if not good or (good == "groceries" and ("grain" in pressures or facts.grain_at_risk)):
            continue
        if item.args.get("goal") not in (f"民生 {good}", "饥荒", "变法备粮", "原料 wood"):
            continue
        s = world.state(item.args.get("state"))
        building = s.buildings.get(key) if s else None
        if (not s or s.isolated or not s.incorporated or not building or not building.can_queue or building.queued
                or building.levels and (not amount(building.employment) or building.employment < .6)):
            continue
        turmoil = number(getattr(s, "turmoil", None))
        local = turmoil if turmoil is not None and 0 <= turmoil <= 1 else 0
        weight = pressures[good] + .25 * local + (.1 if good == "grain" else 0)
        matches.append(((s.famine, weight, item.priority), item.key, s.name, good))
    return max(matches) if matches else None


def manage(world, facts, row, warning, items, blocked, targets, complete):
    """A relief action does not count as territorial progress or as a successful conclusion."""
    if not warning:
        return
    in_case = row["key"] == qing.BOXER
    if (warning["phase"] == "active" and not in_case) or (not in_case and row["key"] != "je_warlord_china"):
        return
    share, left = warning["national_share"], warning["days_left"]
    row["boxer"] = dict(warning)
    if in_case:
        left = row["days_left"]
        owned = homeland_condition({"outcomes": row["live_outcomes"]})
        row["boxer"].update(days_left=left, owns_all_han_homelands=owned)
        if owned is True:
            return
        targets.discard(("policy", "sol"))
        row.update(decision="observe", feasibility="containment", goal="持有全部汉文化本土且没有分属地区",
                   reason="汉本土归属未达标" if owned is False else "无法核实汉文化本土归属")
        row["reason"] += "，未找到可核实的和平收回路径。不为日志开战，仅缓解民生冲击"
        row["failure_cost"].append("超时两条路径均扣一点统一，保留现政体的选项会增加汉文化激进派")
        gap(row, "action", "peaceful_transfer", "没有可验证的缺失州及和平移交条件，不自动发起外交博弈")
    elif warning["phase"] == "recovery":
        row["reason"] += "。义和团超时后跟踪近期激进化和必需品压力"
    else:
        row["reason"] += "。义和团预警，触发还需泛民族主义、汉文化激进派至少 10% 和本土州归属不完整"
        if qing.defer_pan_nationalism(world):
            row["reason"] += "。有替代科研时后置泛民族主义，科技扩散仍可能触发"
        gap(row, "observation", "han_radical_share, han_homelands", "全国比例仅作预警，不能判定文化人口或本土归属")
    if share is not None:
        row["reason"] += f"。全国激进派 {share:.1%}"
        if warning["change"] is not None:
            row["reason"] += f"，较前次 {100 * warning['change']:+.2f} 个百分点"
    if in_case or warning["phase"] == "recovery":
        row["risk"] = ("critical" if (left is not None and left <= 180) or (share is not None and share >= .30)
                       or (facts.unity is not None and facts.unity <= 2) else "high")
    elif warning["phase"] != "precaution" and row["risk"] == "normal":
        row["risk"] = "high"
    if not complete:
        return
    pressures = _pressures(world)
    row["boxer"]["price_ratios"] = pressures
    if not world.prices:
        gap(row, "observation", "prices", "本轮未核实必需品供需，不新增生产或关税动作")
    if any(s.famine for s in world.states):
        targets.update(("response", i.key) for i in items if i.kind == "set_decree"
                       and i.args.get("decree") in ("紧急救济", "Emergency Relief"))
    targets.add(("policy", "sol"))
    for item in items:
        if item.kind != "trade_policy" or item.args.get("goods") not in pressures:
            continue
        if (item.args.get("side"), item.args.get("policy")) in (
                ("Import", "TariffsNone"), ("Export", "TariffsHigh"), ("Export", "TariffsMax")):
            targets.add(("relief_trade", (item.key, item.args["policy"])))
    proposal = _project(world, facts, items, blocked, pressures)
    if proposal:
        _, key, state, good = proposal
        targets.add(("response", key))
        row["boxer"]["project"] = key
        row["reason"] += f"。{STAPLES[good][0]}价格为基价的 {pressures[good]:.0%}，先比较{state}的供应项目"
    elif pressures:
        row["reason"] += "。存在民生品短缺，尚无同时满足财政、雇佣和原料条件的增产项目"
    if in_case and not proposal and not any(t[0] in ("response", "relief_trade") for t in targets):
        row["reason"] += "。继续核对物价、动乱和实际法律，不推断激进派已减少"
