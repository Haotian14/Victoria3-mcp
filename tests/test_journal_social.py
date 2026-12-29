"""Qing 1900–1905 political risk and previously unproductive monthly reviews."""
from dataclasses import replace
import json

import pytest

from agent.actions import ActionResult
from agent.game import Date
from agent.memory import Memory
from agent.observe import IGRow, LawRow
from agent.strategy import journal, plan
from agent.strategy.facts import derive
from test_journal_manager import GD, game, item, record_applied, review
from test_qing import forecast
from test_strategy import _row


UNITY = dict(key="je_warlord_china", instance_id="5", has_progress=True, progress_value=5, goal_total=5)
BOXER = dict(key="je_boxer_rebellion", instance_id="77", timeout_days="29",
             outcomes=[dict(conditions="完成条件：；X拥有所有汉本土，并且没有汉本土是分属地区", effect="触发天命事件"),
                       dict(timeout=True, conditions="将会在4周，1天后耗尽时间", effect="触发扶清作匡汉事件")])
TECH = "pan-nationalism"
RICE = "building_rice_farm"
FOOD = "building_food_industry"


def china(share=.16, **changes):
    s = forecast(**{**dict(population=500_000_000, radicals=500_000_000 * share,
                           fragile_unity=5, conflict=False, sol=8.5), **changes})
    s.prices["grain"] = dict(buy=121, sell=100, base=20, price=23.2)
    s.prices["groceries"] = dict(buy=135, sell=100, base=30, price=37.8)
    for state, unrest in zip(s.states, (.12, .42, .20)):
        state.turmoil = unrest
        state.buildings[RICE] = _row(RICE, 4)
        state.buildings[FOOD] = _row(FOOD, 1)
    return s


def case(*entries, day="1900.12.1", share=.16, **kw):
    return game(*entries, day=day, dto=china(share), **{"researched": {TECH}, **kw})


@pytest.mark.parametrize("known,expected", [(set(), None), ({"nationalism"}, "precaution"),
                                             ({TECH}, "exposed")])
def test_boxer_precondition_warning_is_not_an_assertion_about_han_population(known, expected):
    w = case(UNITY, researched=known)
    _, summary = review(w, Memory())
    info = summary.get("boxer_monitor", {})
    assert info.get("phase") == expected
    if expected:
        assert info["han_radical_share"] is info["owns_all_han_homelands"] is None
        assert info["national_share"] == .16
        assert "全国比例仅作预警" in str(summary["entries"][0]["gaps"])
    assert "boxer_monitor" not in review(case(UNITY, share=.08, researched=known), Memory())[1]


def test_ongoing_boxer_follows_actual_owner_check_not_a_guess_from_national_share():
    w = case(UNITY, BOXER, share=.08)
    _, data = review(w, Memory())
    row = data["entries"][1]
    assert row["boxer"]["phase"] == "active" and row["boxer"]["owns_all_han_homelands"] is False
    assert row["boxer"]["han_radical_share"] is None
    assert row["decision"] == "observe" and row["feasibility"] == "containment"
    assert row["risk"] == "critical"
    assert "不为日志开战" in row["reason"] and "扣一点统一" in str(row["failure_cost"])
    assert not row["actions"] and any(g["field"] == "peaceful_transfer" for g in row["gaps"])
    complete = dict(BOXER, outcomes=[dict(conditions="完成条件：；（*）拥有所有汉本土，并且没有汉本土是分属地区")])
    _, data = review(case(complete), Memory())
    assert data["entries"][0]["decision"] == "await_resolution"


def test_crisis_matches_supply_location_and_checked_trade_without_starting_war():
    w = case(BOXER, share=.3284)
    choices = [item(w, "build", building=RICE, goal="民生 grain", state=k) for k in (1, 2)]
    choices.extend([item(w, "build", building=FOOD, goal="民生 groceries", state=3),
                    item(w, "trade_policy", goods="grain", side="Import", policy="TariffsNone"),
                    item(w, "trade_policy", goods="grain", side="Import", policy="TariffsHigh")])
    mem = Memory()
    ranked, data = journal.prioritize(GD, w, derive(GD, w), mem, choices)
    assert [i.key for i in ranked] == [i.key for i in choices]
    assert [i for i, (before, after) in enumerate(zip(choices, ranked)) if before.priority < after.priority] == [1, 3]
    assert ranked[1].cost == choices[1].cost and ranked[1].priority <= choices[1].priority * 1.15
    p, data = review(w, mem, choices)
    row = data["entries"][0]
    assert row["boxer"]["project"] == choices[1].key
    assert any(a["kind"] == "trade_policy" and a["args"]["policy"] == "TariffsNone" for a in row["actions"])
    assert not any(a["args"].get("building") == FOOD for a in row["actions"])
    assert "汉本土归属未达标" in row["reason"] and row["outcomes"][0]["met"] is False
    record_applied(mem, p)
    restored = Memory(journal=json.loads(json.dumps(mem.journal)))
    _, after = review(case(BOXER, day="1901.1.1", share=.31), restored)
    assert after["entries"][0]["boxer"]["change"] == pytest.approx(-.0184)


@pytest.mark.parametrize("cause", ["war", "fiscal", "cooldown", "unknown", "incomplete", "idle"])
def test_crisis_does_not_add_unpriced_or_ineligible_projects(cause):
    s = china(.33, money=100 if cause == "fiscal" else 40_000_000)
    if cause == "unknown":
        s.prices.clear()
    if cause == "idle":
        s.states[0].buildings[RICE].employment = .2
    w = game(BOXER, dto=s, wars=[{"name": "ongoing"}] if cause == "war" else (), complete=cause != "incomplete")
    proposal = item(w, "build", building=RICE, state=1, goal="民生 grain")
    mem = Memory(blocked={proposal.key: 50000} if cause == "cooldown" else {})
    changed, _ = journal.prioritize(GD, w, derive(GD, w), mem, [proposal])
    assert changed == [proposal]


def test_timeout_event_and_receipt_survive_disappearance_with_limited_followup():
    mem = Memory()
    review(case(UNITY, BOXER, day="1905.11.1", share=.2392), mem, commit=True)
    event = dict(key="boxer_rebellion_events.3", id=469762245, title="扶清作匡汉",
                 options=[dict(option=0, text="这些屈辱会结束吗？", enabled=True, default=False)])
    w = case(UNITY, day="1905.12.1", share=.2392, events=[event])
    p = plan.prepare(GD, w, mem, urgent=True)
    assert len(p.approved) == 1 and p.approved[0].kind == "event"
    journal.record(mem, p)
    journal.record(mem, p, [ActionResult(True, "confirmed")])
    mem = Memory(journal=json.loads(json.dumps(mem.journal)))
    for month in (1, 2):
        _, data = review(case(UNITY, day=f"1906.{month}.1", share=.4041), mem, commit=True)
    assert data["boxer_monitor"]["phase"] == "recovery"
    closed = data["closed"][0]
    assert closed["outcome"] == "timeout_event_observed"
    assert closed["outcome_event"]["option"] == 0 and closed["outcome_event"]["result"] == "applied"
    assert "两项均扣一点统一" in closed["outcome_event"]["reason"]
    _, later = review(case(UNITY, day="1907.1.1", share=.25), mem)
    assert "boxer_monitor" not in later



def test_outcome_survives_replay_without_archival_history(tmp_path):
    from agent import replay
    event = dict(key="boxer_rebellion_events.3", date="1905.12.1", reason="unrelated text")
    m = Memory(journal=dict(closed=[dict(id="boxer#1", key="je_boxer_rebellion", outcome_event=event),
                                    "untyped legacy case", None]))
    w = case(UNITY, day="1906.1.1", share=.4041)
    p = plan.prepare(GD, w, m)
    assert p.ledger["journal"]["boxer_monitor"]["phase"] == "recovery"
    sample = replay.load(tmp_path, replay.record(tmp_path, w, m, p))
    assert "closed" not in sample.memory.journal
    assert sample.memory.journal["boxer_outcome"]["outcome_event"] == {
        "key": "boxer_rebellion_events.3", "date": "1905.12.1"}
    assert replay.compare(sample)["identical"]
    later = case(UNITY, day="1907.1.1", share=.4041)
    assert "boxer_monitor" not in review(later, sample.memory)[1]


def test_active_boxer_id_and_branch_dates_are_checked():
    from agent.strategy.journal_crises import _last_outcome
    w = case(UNITY, day="1905.12.5")
    event = dict(key="boxer_rebellion_events.3", date="1905.12.1")
    m = Memory(journal=dict(active={"case1": dict(key="je_boxer_rebellion", outcome_event=event)}))
    assert _last_outcome(w, m, ({}, {"id": "case1"})) == (event["key"], event["date"])
    assert _last_outcome(w, m, ({}, {"id": "case2"})) == (None, None)
    for day in ("1906.1.1", "1905.2.31", "bad"):
        event["date"] = day
        assert _last_outcome(w, m, None) == (None, None)


def test_full_unity_is_not_success_and_live_history_overrides_unknown_variables():
    raw = dict(UNITY, outcomes=[dict(conditions="完成条件：；X成功结束义和团运动；（*）不再是未受认可国家；X成功完成消灭君主制日志条目")])
    _, data = review(case(raw, share=.05), Memory())
    row = data["entries"][0]
    assert row["unity_conditions"] == dict(boxer_victory=False, recognized=True, abolition=False)
    assert row["outcomes"][0]["met"] is False and row["decision"] != "await_resolution"
    assert "仍未达成义和团胜利" in row["reason"]
    assert not any("won_boxer_rebellion" in g["field"] for g in row["gaps"])


def laws(s, *keys):
    for key in keys:
        group = GD.laws[key]["group"]
        s.laws[group] = LawRow(group, key, GD.name("laws", key), [])
    return s


@pytest.mark.parametrize("key", ["je_corn_laws", "je_liberalism_2", "je_liberalism_3", "je_communism_2"])
def test_out_of_route_goals_are_not_kept_in_a_perpetual_no_candidate_loop(key):
    s = laws(china(), "law_protectionism", "law_censorship", "law_freedom_of_conscience",
             "law_monarchy", "law_anti_strike_laws")
    w = game(dict(key=key), dto=s)
    p, data = review(w, Memory())
    row = data["entries"][0]
    assert row["decision"] == "decline" and row["feasibility"] == "outside_policy"
    assert "改革路线" in row["reason"] and row["route_gap"]["required"]
    assert not p.approved and "candidates" not in {g["field"] for g in row["gaps"]}


def test_new_legal_opportunity_is_evaluated_again_when_it_appears():
    s = laws(china(), "law_protectionism")
    w = game(dict(key="je_corn_laws"), dto=s)
    mem = Memory()
    review(w, mem, commit=True)
    w = replace(w, date=Date(1836, 2, 1))
    choice = item(w, "enact_law", law="law_free_trade")
    _, data = review(w, mem, [choice])
    assert data["entries"][0]["decision"] == "act"


def test_late_urbanization_uses_actual_population_tooltip_and_existing_industry():
    s = laws(china(), "law_commercialized_agriculture", "law_graduated_taxation")
    s.igs = [IGRow(0, "实业家", .2, False, False)]
    state = s.states[1]
    state.buildings["building_subsistence_rice_farm"] = _row("building_subsistence_rice_farm", 45,
                                                              employed=190_000)
    state.buildings["building_textile_mill"] = _row("building_textile_mill", 4)
    entry = dict(key="je_urbanization_events_1", outcomes=[dict(
        conditions="完成条件：；X大清的人口的自给农比例小于 35%（当前为 38%）；（*）大清未制定任何形式的农奴制")])
    w = game(entry, dto=s)
    proposal = item(w, "build", state=2, building="building_textile_mill", goal="民生 clothes")
    mem = Memory()
    _, data = review(w, mem, [proposal], commit=True)
    row = data["entries"][0]
    assert row["employment"]["peasant_share"] == .38 and row["employment"]["project"] == proposal.key
    assert all(t[0] != "exit" for t in row["targets"])
    assert "38.0%" in row["reason"] and "自给农" in row["reason"]
    later = dict(entry, outcomes=[dict(conditions="（*）大清的人口的自给农比例小于 35%（当前为 35%）")])
    _, data = review(game(later, day="1836.2.1", dto=s), mem)
    assert data["entries"][0]["decision"] == "await_resolution"
