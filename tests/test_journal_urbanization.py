"""Conservative location choices and credit for already approved projects."""
from dataclasses import replace
import json

import pytest

from agent.actions import ActionResult
from agent.memory import Memory
from agent.strategy import journal
from agent.strategy.allocation import coordinate
from agent.strategy.facts import derive
from test_journal_manager import GD, game, item, record_applied, review, urban_snapshot
from test_strategy import _row


ENTRY = dict(key="je_urbanization_events_2", instance_id="15025")
TOOLS = "building_tooling_workshop"
LOG = "building_logging_camp"
SECTOR = "building_construction_sector"
ADMIN = "building_government_administration"
UNIVERSITY = "building_university"


def initial():
    s = urban_snapshot([6, 4, 3], [620, 485, 350], [100] * 3)
    s.country.update(conflict=False, construction=22, construction_used=22, government_construction_used=22)
    for state in s.states:
        state.buildings[LOG] = _row(LOG, 2)
        for k in (TOOLS, ADMIN, SECTOR, UNIVERSITY):
            state.buildings[k] = _row(k)
    return s


def on(month, s=None, **kw):
    return game(ENTRY, dto=s or initial(), day=f"1836.{month}.1", **kw)


def build(w, sid, key=TOOLS, score=214, goal="原料 tools"):
    return replace(item(w, "build", building=key, state=sid, goal=goal), priority=score)


def stalled(months=3):
    mem = Memory()
    for m in range(1, months + 1):
        w = on(m)
        choices = [build(w, 1, score=230), build(w, 2)]
        _, data = review(w, mem, choices, commit=True)
        assert data["entries"][0]["obstruction"]["months"] == m
    return Memory(journal=json.loads(json.dumps(mem.journal)))


@pytest.mark.parametrize("key,credit", [(ADMIN, 20), (UNIVERSITY, 20), (SECTOR, 5), (LOG, 5), (TOOLS, 20)])
def test_approved_project_credited_then_observed_without_assuming_immediate_growth(key, credit):
    s, memory = initial(), Memory()
    w = on(1, s)
    choice = build(w, 2, key, 220)
    p, data = review(w, memory, [choice])
    row = data["entries"][0]
    assert p.approved and row["decision"] == "act"
    assert row["actions"][0]["contribution"]["projected_points"] == credit
    assert row["urbanization"]["five"] == 1 and "待建成后核验" in row["reason"]
    if key != TOOLS:
        assert p.approved[0].priority == choice.priority
    record_applied(memory, p)
    memory = Memory(journal=json.loads(json.dumps(memory.journal)))
    building = s.states[1].buildings[key]
    building.queued = 1
    _, queued = review(on(2, s), memory, commit=True)
    details = queued["entries"][0]["urbanization"]
    assert details["readbacks"][0]["status"] == "queued" and details["five"] == 1
    if credit >= 15:
        assert 2 in details["queued"]
    building.queued, building.levels = 0, building.levels + 1
    _, built = review(on(3, s), memory, commit=True)
    assert built["entries"][0]["urbanization"]["readbacks"][0]["status"] == "building_complete"
    s.states[1].urbanization += credit
    if credit >= 15:
        s.states[1].buildings["building_urban_center"].levels = 5
    _, observed = review(on(4, s), memory, commit=True)
    info = observed["entries"][0]["urbanization"]
    assert info["readbacks"][0]["status"] == "growth_observed"
    assert not info["pending"] and info["five"] == 1 + (credit >= 15)


def test_failed_or_unrelated_orders_are_not_recorded_as_progress():
    w, memory = on(1), Memory()
    p, report = review(w, memory, [build(w, 2, SECTOR)], commit=True)
    journal.record(memory, p, [ActionResult(False, "simulated", status="rejected")])
    ref = report["entries"][0]["id"]
    assert not memory.journal["active"][ref]["urban_work"]
    _, subsequent = review(on(2), memory, [build(on(2), 1, SECTOR)])
    assert not subsequent["entries"][0]["actions"]


def test_urban_stall_follows_the_goal_and_displays_the_best_actual_candidate():
    mem = Memory()
    for month, product in enumerate((TOOLS, "building_paper_mill", TOOLS), 1):
        w = on(month)
        projects = [build(w, 2, product, score) for score in (60, 65, 67, 68, 83)]
        projects = [replace(p, key=f"{p.key}:{index}", blocked="本月无施工窗口")
                    for index, p in enumerate(projects)]
        _, result = review(w, mem, projects, commit=True)
        row = result["entries"][0]
        assert len(row["actions"]) == 4 and row["rejected_count"] == 5
        assert row["urbanization"]["primary"] == projects[-1].key == row["actions"][0]["id"]
        assert row["obstruction"]["objective"] == "urbanization:five"
        assert row["obstruction"]["months"] == month
    s = initial()
    s.states[2].buildings["building_urban_center"].levels = 5
    s.states[2].urbanization = 501
    w = on(4, s)
    _, report = review(w, mem, [replace(build(w, 2), blocked="本月无施工窗口")], commit=True)
    assert report["entries"][0]["obstruction"]["months"] == 1


def test_swapping_one_equal_cost_site_preserves_budget_order_and_no_other_project():
    w, mem = on(4), stalled()
    choices = [build(w, 1, score=230), build(w, 2), build(w, 3, ADMIN, 192, "行政")]
    initial_plan, _ = review(w, Memory(), choices)
    next_plan, data = review(w, mem, choices)
    assert [i.key for i in initial_plan.approved] == [choices[0].key]
    assert [i.key for i in next_plan.approved] == [choices[1].key]
    assert initial_plan.ledger["totals"] == next_plan.ledger["totals"]
    assert initial_plan.ledger["construction"] == next_plan.ledger["construction"]
    row = data["entries"][0]
    assert row["urbanization"]["site_choice"]["changed"]
    assert row["urbanization"]["primary"] == choices[1].key
    assert next_plan.approved[0].cost == choices[0].cost
    assert row["urbanization"]["site_choice"]["utility_loss"] == pytest.approx(16 / 230)
    assert [i.priority for i in choices] == [230, 214, 192]
    assert choices[1].args["state"] == 2


@pytest.mark.parametrize("guard", ["war", "threat", "conflict", "emergency", "famine", "weak_supply",
                                   "missing_supplier", "not_hiring", "no_labor", "isolated", "cooldown",
                                   "too_expensive", "other_goal", "too_far", "no_meter", "low_gain",
                                   "different_methods", "dependency", "conflicting_order", "reserved",
                                   "critical_input", "already_queued", "too_soon", "not_affordable"])
def test_site_preference_never_bypasses_guards(guard):
    s, mem, kw = initial(), stalled(), {}
    state = s.states[1]
    if guard == "war":
        kw["wars"] = [{"name": "war"}]
    if guard == "threat":
        kw["plays"] = [{"targeted": True}]
    if guard == "conflict":
        s.country["conflict"] = True
    if guard == "emergency":
        s.country["money"] = 100
    if guard == "famine":
        state.famine = True
    if guard == "weak_supply":
        s.prices["wood"].update(buy=500, sell=5)
    if guard == "missing_supplier":
        kw["researched"] = {"steelworking"}  # Local wood is not a source of iron.
    if guard == "not_hiring":
        state.buildings[LOG].employment = .1
    if guard == "no_labor":
        state.unemployed = 0
    if guard == "isolated":
        state.isolated = True
    if guard == "too_far":
        state.urbanization = 475
    if guard == "no_meter":
        state.urbanization_per_level = None
    if guard == "different_methods":
        s.states[0].buildings[TOOLS].levels = 3
    if guard == "already_queued":
        state.buildings[TOOLS].queued = 1
    if guard == "too_soon":
        mem = stalled(2)
    w = on(3 if guard == "too_soon" else 4, s, **kw)
    goal = "框架备料 tools" if guard == "critical_input" else "原料 tools"
    first = build(w, 1, score=230, goal=goal)
    second = build(w, 2, score=210 if guard == "low_gain" else 214,
                   goal="产业" if guard == "other_goal" else goal)
    if guard == "cooldown":
        mem.blocked[second.key] = 30000
    if guard == "too_expensive":
        second = replace(second, cost=replace(second.cost, weekly=second.cost.weekly + 1))
    if guard == "not_affordable":
        second = replace(second, cost=replace(second.cost, weekly=None))
    if guard == "reserved":
        second = replace(second, blocked="ineligible")
    choices = [first, second]
    if guard == "dependency":
        choices.append(replace(build(w, 3), requires=(first.key,)))
    if guard == "conflicting_order":
        choices.append(item(w, "set_pm", state=2, building=TOOLS, pm="pm_crude_tools"))
    ranked, report = journal.prioritize(GD, w, derive(GD, w), mem, choices)
    assert [r.key for r in ranked] == [r.key for r in choices]
    assert not report["entries"][0]["urbanization"].get("site_choice", {}).get("changed")
    assert ranked[0].priority == first.priority and ranked[1].priority < ranked[0].priority


def test_admission_can_still_refuse_both_sites_after_comparison():
    mem = stalled()
    s = initial()
    s.government_queue = None
    s.country["queue_government"] = 2
    w = on(4, s)
    choices = [build(w, 1, score=230), build(w, 2)]
    f = derive(GD, w)
    ranked, _ = journal.prioritize(GD, w, f, mem, choices)
    assert ranked[0].key == choices[0].key  # No location preference on an unreadable queue.
    p = coordinate(GD, w, f, ranked, mem.blocked)
    assert not p.approved and all(r.code == "observation" for r in p.rejected)


def test_unresolved_readback_only_guards_its_own_city_when_more_than_one_state_needed():
    mem = stalled()
    location = next(iter(mem.journal["active"].values()))
    location["urban_work"] = [dict(id="older", state=3, building=ADMIN, before=350, expected_level=1)]
    w = on(4)
    choices = [build(w, 1, score=230), build(w, 2)]
    ranked, _ = journal.prioritize(GD, w, derive(GD, w), mem, choices)
    assert ranked[0].key == choices[1].key
    location["urban_work"][0]["state"] = 2
    ranked, _ = journal.prioritize(GD, w, derive(GD, w), mem, choices)
    assert ranked[0].key == choices[0].key


def test_leading_rejected_state_and_displayed_city_agree_after_actual_ranking():
    s = urban_snapshot([6, 4, 4], [620, 485, 470], [100] * 3)
    w = on(1, s)
    blocked = [replace(build(w, sid, "building_paper_mill", score), blocked="候补上限")
               for sid, score in ((2, 180), (3, 250))]
    _, report = review(w, Memory(), blocked)
    row = report["entries"][0]
    assert row["urbanization"]["primary"] == blocked[1].key
    assert "州3" in row["reason"] and "州2" not in row["reason"]
