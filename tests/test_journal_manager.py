"""Offline journal management from monthly planning through resume and closure."""
from dataclasses import replace
import importlib.util
import json
from pathlib import Path

import pytest

from agent import gamedata
from agent.actions import ActionResult
from agent.game import Date
from agent.memory import Memory
from agent.observe import LawRow
from agent.strategy import journal, plan
from agent.strategy.allocation import coordinate
from agent.strategy.config import Decision
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from agent.strategy.journal_conditions import catalog
from pipeline_support import world
from test_petitions import LAW, petition, view
from test_qing import forecast
from test_strategy import _row


GD = gamedata.get()
RECOGNITION = "je_earn_recognition"
OPIUM = "je_opium_obsession"


def game(*entries, day="1836.1.1", country=None, complete=True, dto=None, **changes):
    dto = dto or forecast(**(country or {}))
    dto.date = Date.parse(day)
    return world(dto, journal={"journal_entries": entries, "complete": complete},
                 **{"wars": (), "plays": (), **changes})


def item(w, kind, **args):
    return intent(GD, w, Decision(kind, args, "test"), "test", 75)


def review(w, memory, choices=(), *, urgent=False, commit=False):
    f = derive(GD, w)
    changed, report = journal.prioritize(GD, w, f, memory, choices, urgent=urgent)
    p = coordinate(GD, w, f, changed, memory.blocked)
    p.ledger["journal"] = journal.finalize(report, p)
    if commit:
        journal.record(memory, p)
    json.dumps(report, allow_nan=False)
    json.dumps(memory.journal, allow_nan=False)
    return p, report


def record_applied(memory, p):
    journal.record(memory, p)
    journal.record(memory, p, [ActionResult(True, i.key, "read back") for i in p.approved])


def test_complete_catalog_and_unknown_key_are_individually_analyzed():
    entries = [dict(key=k, instance_id=str(i)) for i, k in enumerate(catalog()["entries"])]
    assert len(entries) >= 449
    entries.append(dict(key="modded_future_entry", status="维持地方稳定", goal="je_modded_goal",
                        timeout_days="15", unavailable=["State.GetTurmoil"],
                        outcomes=[dict(conditions="实际目标", timeout=False, effect="奖励"),
                                  dict(timeout=True, effect="失去支持")],
                        buttons=[dict(name="未知按钮", possible=True, cost=500)]))
    w, mem = game(*entries), Memory()
    _, review_data = review(w, mem, commit=True)
    assert len(mem.journal["active"]) == len(entries) == len(review_data["entries"])
    assert all(row["decision"] and row["reason"] and row["next_review"] for row in review_data["entries"])
    unknown = next(row for row in review_data["entries"] if row["key"] == "modded_future_entry")
    assert unknown["risk"] == "critical" and unknown["goal"] == "实际目标"
    assert unknown["failure_cost"] == ["失去支持"]
    assert unknown["options"][0]["decision"] == "defer" and not unknown["actions"]
    assert "State.GetTurmoil" in {g["field"] for g in unknown["gaps"]}


def test_preview_does_not_commit_and_only_real_days_affect_trends():
    def bar(value):
        return dict(key=RECOGNITION, instance_id="7", has_progress=False, progress_value="0",
                    goal_total="1", bars=[dict(name="认可", value=str(value), max="200")])
    mem = Memory()
    w = game(bar(0))
    _, first = review(w, mem)
    assert not mem.journal
    assert first["entries"][0]["progress"][0]["value"] == 0
    review(w, mem, commit=True)
    review(game(bar(1)), mem, commit=True)
    _, next_day = review(game(bar(3), day="1836.2.1"), mem, commit=True)
    row = next_day["entries"][0]
    assert row["observations"] == 2 and row["trend"] == "rising"
    assert row["progress"][0]["per_30_days"] == pytest.approx(60 / 31, rel=1e-5)
    assert len(mem.journal["active"][row["id"]]["samples"]) == 2
    restored = Memory(journal=json.loads(json.dumps(mem.journal)))
    _, last = review(game(bar(3), day="1836.3.1"), restored, commit=True)
    assert last["entries"][0]["progress"][0]["steady_days"] == 29
    assert last["entries"][0]["id"] == row["id"]


@pytest.mark.parametrize("identified", [True, False])
def test_reordering_duplicate_entries_uses_handle_or_deadline(identified):
    def entry(i, days):
        return dict(key="je_dynamic", instance_id=str(i) if identified else None, timeout_days=days)
    mem = Memory()
    _, first = review(game(entry(101, 91), entry(102, 180)), mem, commit=True)
    _, second = review(game(entry(102, 149), entry(101, 60), day="1836.2.1"), mem)
    assert [r["id"] for r in first["entries"]] == [r["id"] for r in reversed(second["entries"])]
    assert [r["ambiguous"] for r in second["entries"]] == [not identified] * 2


def test_missing_scan_and_event_replan_do_not_retire_an_instance():
    mem = Memory()
    review(game(dict(key="je_future", instance_id="300")), mem, commit=True)
    for w, urgent in ((game(day="1836.2.1", complete=False), False),
                      (game(day="1836.2.7"), True), (game(day="1836.2.8", events=[{"id": 1}]), False)):
        _, report = review(w, mem, urgent=urgent, commit=True)
        assert not report["closed"] and not report["missing"] and not report["complete"]
    for _ in range(2):
        _, missing = review(game(day="1836.3.1"), mem, commit=True)
        assert len(missing["missing"]) == 1
    _, final = review(game(day="1836.4.1"), mem, commit=True)
    assert final["closed"][0]["outcome"] == "unknown"
    assert not mem.journal["active"]
    _, again = review(game(dict(key="je_future", instance_id="300"), day="1836.5.1"), mem)
    assert again["entries"][0]["id"] != final["closed"][0]["id"]


@pytest.mark.parametrize("fault", ["duplicate", "ambiguous", "selected", "missing", "cooldown", "other", "inactive"])
def test_scripted_buttons_are_never_selected_by_default(fault):
    button = {"name": "禁止鸦片贸易", "possible": True, "selected": fault == "selected", "cooldown": fault == "cooldown"}
    if fault == "other":
        button["name"] = "解除鸦片禁令"
    entry = dict(key=OPIUM, instance_id="91", buttons=[button], active=fault != "inactive")
    entries = [entry]
    if fault == "duplicate":
        entries.append({**entry, "instance_id": "92"})
    if fault == "ambiguous":
        entries = [{**entry, "instance_id": None}, {**entry, "instance_id": None, "buttons": []}]
    w = game(*entries, country={"opium_target": True}, complete=fault != "missing")
    candidate = item(w, "journal", entry=OPIUM, button=button["name"])
    p, _ = review(w, Memory(), [candidate])
    assert not p.approved and p.rejected[0].code == "precondition"


@pytest.mark.parametrize("delivery", ["pending", "applied", "unknown", "noop"])
def test_same_instance_receipt_survives_reload_and_blocks_repeat(delivery, monkeypatch):
    from agent.strategy.config import profile_for_tag
    monkeypatch.setitem(profile_for_tag("CHI"), "opium_war", "continue_resistance")
    entry = dict(key=OPIUM, instance_id="15025", buttons=[dict(name="禁止鸦片贸易", possible=True)])
    w = game(entry, country={"opium_target": True})
    mem = Memory()
    choice = item(w, "journal", entry=OPIUM, button="禁止鸦片贸易")
    p, _ = review(w, mem, [choice], commit=True)
    assert p.approved[0].args["instance_id"] == "15025"
    if delivery != "pending":
        journal.record(mem, p, [ActionResult(delivery == "applied", "ban", status=delivery)])
    restored = Memory(journal=json.loads(json.dumps(mem.journal)))
    repeated, _ = review(w, restored, [choice])
    assert not repeated.approved and "禁止重发" in repeated.rejected[0].reason


def test_petition_extension_readback_and_early_law_enactment_survive_disappearance():
    mem = Memory()
    start = replace(view(petition()), date=Date(1852, 12, 1))
    p = plan.prepare(GD, start, mem)
    record_applied(mem, p)
    row = p.ledger["journal"]["entries"][0]
    assert row["petition"]["law"] == LAW and row["days_left"] == 239
    assert {a["kind"] for a in row["actions"] if a["status"] == "approved"} == {"journal", "enact_law"}
    assert not any(g["field"].startswith("exists = scope:government_petition_law") for g in row["gaps"])
    extended = replace(view(petition(timeout_days="1303", buttons=[])), date=Date(1853, 1, 1))
    _, data = review(extended, mem, commit=True)
    assert data["entries"][0]["extension"] == {"date": "1853.1.1", "days": 1095, "confirmed": True}
    mem = Memory(journal=json.loads(json.dumps(mem.journal)))
    gone = replace(view(current=LAW), date=Date(1853, 2, 1))
    _, absent = review(gone, mem, commit=True)
    assert absent["missing"][0]["evidence"]["current_law"] == LAW
    _, closed = review(replace(gone, date=Date(1853, 3, 1)), mem, commit=True)
    result = closed["closed"][0]
    assert result["law"] == LAW and result["by_deadline"] is True
    assert result["outcome"] == "law_active" and result["deadline"] != result["initial_deadline"]
    assert {i["kind"] for i in result["receipts"]} == {"journal", "enact_law"}


@pytest.mark.parametrize("current,expected", [(LAW, "law_active"), ("law_guild_system", "law_not_active")])
def test_after_deadline_observation_does_not_prove_timely_fulfilment(current, expected):
    mem = Memory()
    review(view(petition(timeout_days="5")), mem, commit=True)
    for month in (2, 3):
        _, result = review(replace(view(current=current), date=Date(1836, month, 1)), mem, commit=True)
    closed = result["closed"][0]
    assert closed["outcome"] == expected and closed["by_deadline"] is None


def test_qing_risk_climate_recognition_and_political_objectives_share_actions():
    s = forecast(literacy=.16, fragile_unity=4)
    s.laws["lawgroup_land_reform"] = LawRow("lawgroup_land_reform", "law_serfdom", "农奴制", [])
    s.states[0].famine = True
    s.prices["grain"] = dict(buy=300, sell=240, price=26, base=20)
    w = game(dict(key="je_krakatoa", bars=[dict(name="温度", value="80.796", max="150")]),
             dict(key="je_warlord_china", has_progress=True, progress_value="4", goal_total="5"),
             dict(key=RECOGNITION, bars=[dict(name="认可", value="0", max="200")]),
             dict(key="je_chinese_missions", buttons=[dict(name="驱逐基督教传教士", possible=True)]),
             dto=s, partner_ranks={"GBR": 7, "SPA": 6, "OTHER": 1})
    choices = [item(w, "set_decree", state=1, decree="紧急救济"), item(w, "enact_law", law="law_tenant_farmers")]
    choices += [item(w, "diplomacy", country=tag, action="improve_relations") for tag in w.partner_ranks]
    _, data = review(w, Memory(), choices)
    climate, unity, recognition, missions = data["entries"]
    assert climate["progress"][0]["value"] == 80.796 and climate["actions"][0]["kind"] == "set_decree"
    assert "4/5" in unity["reason"] and unity["decision"] == "observe"
    assert "农奴制" in recognition["reason"] or "serfdom" in recognition["reason"]
    assert "16.0%" in recognition["reason"] and recognition["decision"] == "act"
    assert [a["args"]["country"] for a in recognition["actions"] if a["kind"] == "diplomacy"] == ["GBR"]
    assert missions["options"][0]["decision"] == "decline"


def test_audit_reports_legacy_missing_rows_separately_and_counts_shared_receipt_once(tmp_path):
    path = Path(__file__).resolve().parents[1] / "tools" / "audit_journal.py"
    spec = importlib.util.spec_from_file_location("audit_journal_test", path)
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    static = audit.audit_catalog()
    assert static["ok"] and static["analyzed"] == static["entries"] and not static["proposed_without_observations"]
    w = game(dict(key="je_opium_obsession"), dict(key="je_warlord_china"),
             wars=[dict(name="defensive war")], country=dict(fragile_unity=4))
    d = item(w, "commander_order", name="A")
    m = Memory()
    p, data = review(w, m, [d])
    record_applied(m, p)
    path = tmp_path / "months.jsonl"
    path.write_text("{}\n" + json.dumps({"journal_review": data}) + "\n", encoding="utf-8")
    live = audit.audit_months(path)
    assert live["without_review"] == 1
    assert live["distinct_actions"] == {"applied": 1}
    assert len(live["latest"]) == 2


def test_weekly_index_old_session_new_sibling_and_impending_deadline_are_deduplicated():
    mem = Memory()
    old = dict(key="je_government_petition", instance_id="20", timeout_days="38")
    far = dict(old, instance_id="25", timeout_days="200")
    country = {"tag": "CHI", "fragile_unity": 4}
    day = Date(1836, 1, 8)
    assert not journal.alerts(mem, day, country, [old])
    review(game(old, far, country=country), mem, commit=True)
    old["timeout_days"] = "31"
    far["timeout_days"] = "193"
    new = dict(old, instance_id="33", timeout_days="1825")
    saved = json.dumps(mem.journal)
    alerts = journal.alerts(mem, day, country, [far, new, old])
    assert len(alerts) == 2 and any("31" in line for line in alerts) and any("#33" in line for line in alerts)
    assert json.dumps(mem.journal) == saved
    review(game(old, new, far, day=str(day), country=country), mem, urgent=True, commit=True)
    assert not journal.alerts(mem, day, country, [new, old, far])
    assert len(journal.alerts(mem, day, country, [new, dict(old, possible_buttons=1), far])) == 1
    assert len(journal.alerts(mem, day, country, [new, dict(old, timeout_days="7"), far])) == 1
    assert len(journal.alerts(mem, day, country, [new, old, dict(far, instance_id="99")])) == 1
    assert len(journal.alerts(mem, day, {**country, "fragile_unity": 3}, [new, old, far])) == 1


def test_weekly_anonymous_siblings_use_remaining_time_and_do_not_repeat():
    mem = Memory()
    first = dict(key="je_new", timeout_days=55)
    second = dict(first, timeout_days=85)
    day = Date(1836, 1, 8)
    review(game(first, second), mem, commit=True)
    index = [dict(second, timeout_days=78), dict(first, timeout_days=48)]
    assert not journal.alerts(mem, day, {}, index)
    index.append(dict(first, timeout_days=75))
    assert len(journal.alerts(mem, day, {}, index)) == 1
    review(game(*index, day=str(day)), mem, urgent=True, commit=True)
    assert not journal.alerts(mem, day, {}, index[::-1])


def test_recognition_disappearance_requires_checked_rank():
    mem = Memory()
    review(game(dict(key=RECOGNITION, instance_id="65"), country=dict(rank=5)), mem, commit=True)
    for month in (2, 3):
        _, data = review(game(day=f"1836.{month}.1", country=dict(rank=6)), mem, commit=True)
    assert data["closed"][0]["outcome"] == "recognized"
    assert data["closed"][0]["first_absence"]["rank"] == 6


def urban_snapshot(levels, points=None, thresholds=None):
    s = forecast()
    template = s.states[0]
    s.states = []
    for i, level in enumerate(levels, 1):
        state = replace(template, id=i, name=f"州{i}", buildings={},
                        urbanization=points[i - 1] if points else None,
                        urbanization_per_level=thresholds[i - 1] if thresholds else None,
                        has_urban_center=bool(level) if level is not None else None)
        if level:
            state.buildings["building_urban_center"] = _row("building_urban_center", level)
        state.buildings["building_paper_mill"] = _row("building_paper_mill", 1)
        s.states.append(state)
    return s


def test_qing_1851_urbanization_readback_when_two_states_lack_building_rows():
    levels = [5, 9, 4, 5, 6, 4, 3, 4, 6, 10, 7, 3, 6, 6, 8, 10, 4, 3, 4, 3, 3, 8, 2, 3, 5, None, 4, 1, 1, None]
    data = dict(key="je_urbanization_events_2", instance_id="15025", outcomes=[dict(
        conditions="完成条件：；X大清所有符合条件的 地区中有至少 75%；•（当前 43.33%）；•建筑是城镇中心")])
    w = game(data, dto=urban_snapshot(levels))
    choices = [item(w, "build", state=3, building="building_paper_mill"),
               item(w, "build", state=2, building="building_paper_mill")]
    mem = Memory()
    _, report = review(w, mem, choices, commit=True)
    row = report["entries"][0]
    info = row["urbanization"]
    assert (info["five"], info["ten"], info["required"], info["deficit"]) == (13, 2, 23, 10)
    assert (info["displayed_count"], info["lower_bound"], info["unknown_states"]) == (13, False, [26, 30])
    assert "43.33%" in row["reason"] and "州3" in row["reason"]
    assert [a["args"]["state"] for a in row["actions"]] == [3]
    assert not any(g["field"] == "building_urban_center" for g in row["gaps"])
    levels[2], levels[25], levels[-1] = 5, 0, 0
    after = game(dict(key=data["key"], instance_id="15025"), dto=urban_snapshot(levels), day="1836.2.1")
    _, latest = review(after, mem)
    assert latest["entries"][0]["trend"] == "rising"
    assert latest["entries"][0]["urbanization"]["five"] == 14


def test_nearby_industry_only_receives_bounded_tie_break_and_accounts_for_queued_work():
    s = urban_snapshot([4, 4, 4, 4, 9, 0], [490, 460, 445, 480, 895, 65], [100, 100, 100, 100, 90, 100])
    s.states[3].buildings["building_paper_mill"].queued = 1
    w = game(dict(key="je_urbanization_events_2"), dto=s)
    choices = [item(w, "build", state=i, building="building_paper_mill") for i in range(1, 7)]
    choices.append(replace(choices[0], key="sector", priority=80, decision=Decision(
        "build", dict(state=1, building="building_construction_sector"))))
    items, report = journal.prioritize(GD, w, derive(GD, w), Memory(), choices)
    info = report["entries"][0]["urbanization"]
    assert {v["state"]: v["projects"] for v in info["opportunities"]} == {1: 1, 2: 2, 5: 1}
    assert info["queued"] == [4]
    assert items[6].priority == 80 > items[0].priority > items[1].priority > 75
    assert items[2].priority == items[3].priority == items[5].priority == 75
    assert [item.key for item in items] == [item.key for item in choices]
    assert choices[0].priority == 75


def test_missing_mapping_keeps_lower_bound_and_independent_eligible_states():
    s = urban_snapshot([4, 4, 4, None, 10], [470, 480, 495, None, 1010])
    s.states[0].isolated = True
    s.states[1].buildings["building_paper_mill"].can_queue = False
    w = game(dict(key="je_urbanization_events_2"), dto=s)
    choices = [item(w, "build", state=i, building="building_paper_mill") for i in (1, 2, 3)]
    items, report = journal.prioritize(GD, w, derive(GD, w), Memory(), choices)
    assert items[2].priority > items[1].priority == items[0].priority
    row = report["entries"][0]
    assert row["urbanization"]["lower_bound"] and row["urbanization"]["unknown_states"] == [4]
    assert row["urbanization"]["opportunities"][-1]["source"] == "technology_estimate"


def test_technology_modifiers_never_override_observed_urbanization_threshold():
    s = urban_snapshot([4, 4, 4], [440, 440, 440], [None, 100, 90])
    w = game(dict(key="je_urbanization_events_2"), dto=s, researched={"joint_stock_companies"})
    row = review(w, Memory())[1]["entries"][0]
    assert [(loc["state"], loc["per_level"], loc["source"]) for loc in row["urbanization"]["opportunities"]] == [
        (1, 90, "technology_estimate"), (3, 90, "observed")]


def recognition_state():
    s = forecast(gdp_ranking=1, gdp_per_capita_ranking=236, sol_ranking=213, rank=5,
                 literacy=.28, bureaucracy=-3, bureaucracy_income=14416, institution_level_cost=-4171)
    for law in ("law_slavery_banned", "law_traditionalism", "law_tenant_farmers",
                "law_canton_system", "law_censorship", "law_autocracy"):
        group = GD.laws[law]["group"]
        s.laws[group] = LawRow(group, law, law, [])
    return s


def test_recognition_uses_world_rankings_embassies_and_great_power_relations():
    s = recognition_state()
    entry = dict(key=RECOGNITION, bars=[dict(name="赢得认可", value="0", max="200")])
    w = game(entry, dto=s, partner_ranks={"GBR": 7, "RUS": 7, "SPA": 6},
             partner_relations={"GBR": 2, "RUS": 50, "SPA": 90}, embassy_count=0)
    choices = [item(w, "diplomacy", action="improve_relations", country="GBR"),
               item(w, "build", building="building_government_administration", state=1)]
    row = review(w, Memory(), choices)[1]["entries"][0]
    assert row["recognition"]["net_monthly"] == 0 and row["recognition"]["relations_met"]
    assert row["recognition"]["bureaucracy_gap"] > 4000
    assert row["progress_factors"][0]["missing"] == []
    assert [act["kind"] for act in row["actions"]] == ["build"]
    assert not any(g["code"] == "observation" for g in row["gaps"])
    changed = replace(w, partner_relations={"RUS": 49, "GBR": 2, "SPA": 90}, embassy_count=2)
    row = review(changed, Memory(), choices)[1]["entries"][0]
    assert row["recognition"]["net_monthly"] == 2
    assert not row["recognition"]["relations_met"]
    assert any(a["kind"] == "diplomacy" for a in row["actions"])


def test_recognition_legacy_tooltip_proves_relation_but_missing_embassies_remain_unknown():
    entry = dict(key=RECOGNITION, bars=[dict(name="赢得认可", value="0", max="200")],
                 outcomes=[dict(conditions="完成条件：；（*）任意国家：；•国际地位大于等于 列强；•与大清的关系大于等于 50；X进度条到达200")])
    w = game(entry, dto=recognition_state())
    row = review(w, Memory())[1]["entries"][0]
    assert row["recognition"]["relations_met"] is True and row["recognition"]["relations_source"] == "journal"
    assert row["recognition"]["net_monthly"] is None
    assert row["progress_factors"][0]["missing"] == ["embassy_count"]


def test_mission_turmoil_cannot_be_treated_as_proof_of_religion():
    s = forecast(authority=-5)
    for state, rate in zip(s.states, [.16, .14, .29]):
        state.turmoil = rate
    w = game(dict(key="je_chinese_missions", buttons=[dict(name="驱逐基督教传教士", possible=False)]), dto=s)
    row = review(w, Memory())[1]["entries"][0]
    assert row["turmoil"]["above_threshold"] == 2
    assert row["turmoil"]["highest"][0]["state"] == 3
    assert "未达到 200" in row["reason"] and "不能据此断定传教范围" in row["reason"]
    assert not any(g["field"] == "state.turmoil" for g in row["gaps"])


def test_clickable_but_unknown_button_has_explicit_hold_reason():
    w = game(dict(key="je_mod", buttons=[dict(name="外部提议", possible=True, cost=400)]))
    row = review(w, Memory())[1]["entries"][0]
    assert "暂缓「外部提议」" in row["reason"]
    assert "400" in row["options"][0]["reason"] and not row["actions"]


def climate_month(month, price, *, famine=False, value=30, days=1500):
    s = forecast(sol=7.5)
    s.prices["grain"] = dict(buy=100, sell=100, price=price, base=20)
    for state in s.states:
        state.buildings["building_rice_farm"] = _row("building_rice_farm", 2)
        state.buildings["building_food_industry"] = _row("building_food_industry", 1)
    s.states[1].famine = famine
    w = game(dict(key="je_krakatoa", instance_id="44", bars=[dict(name="气温恢复", value=value, max=150)],
                  timeout_days=days), dto=s, day=f"1853.{month}.1")
    choices = [replace(item(w, "build", state=sid, building="building_rice_farm"), priority=150 - sid)
               for sid in (1, 2, 3)]
    choices.append(replace(item(w, "build", state=2, building="building_food_industry"), priority=160))
    return w, choices


def test_climate_tie_break_only_helps_the_best_grain_source_after_repeated_rejections():
    mem, priorities = Memory(), []
    for month in (1, 2, 2, 3):
        w, choices = climate_month(month, price=23)
        mem.blocked[choices[0].key] = 30000
        p, report = review(w, mem, choices, commit=True)
        row = report["entries"][0]
        assert row["obstruction"]["months"] == month and row["obstruction"]["code"] == "cooldown"
        assert row["food"]["project"] == choices[0].key
        assert [a["id"] for a in row["actions"]] == [choices[0].key]
        assert all(a.key != choices[0].key for a in p.approved)
        decisions, _ = journal.prioritize(GD, w, derive(GD, w), mem, choices)
        assert [a.priority for a in decisions[1:]] == [a.priority for a in choices[1:]]
        priorities.append(row["actions"][0]["priority"])
        mem = Memory(journal=json.loads(json.dumps(mem.journal)), blocked=mem.blocked)
    assert priorities[-1] > priorities[0] and priorities[1] == priorities[0]
    assert "连续 3 个月" in row["reason"]
    w, choices = climate_month(4, price=21)
    _, report = review(w, mem, choices, commit=True)
    assert report["entries"][0]["obstruction"] is None


def test_local_famine_beats_national_tie_but_does_not_create_more_orders():
    w, choices = climate_month(1, price=20, famine=True)
    changed, report = journal.prioritize(GD, w, derive(GD, w), Memory(), choices)
    assert report["entries"][0]["risk"] == "critical"
    assert len(changed) == len(choices)
    assert [i for i, (before, after) in enumerate(zip(choices, changed)) if before.priority < after.priority] == [1]


def test_krakatoa_minor_month_length_noise_does_not_drive_food_processing():
    mem = Memory()
    first, choices = climate_month(1, price=21.8, value=29.933, days=1540)
    review(first, mem, choices, commit=True)
    # Real 1853.2 observation, a projected 11-day lag is below the monthly cadence.
    w, choices = climate_month(2, price=21.4, value=32.334, days=1509)
    changed, report = journal.prioritize(GD, w, derive(GD, w), mem, choices)
    row = report["entries"][0]
    assert 0 < row["food"]["projected_delay_days"] < 31
    assert not row["food"]["signals"] and row["risk"] == "normal"
    assert changed == choices


def liberalism(enacting=None):
    progress = dict(law=enacting, success=.035, advance=0, stall=.528, debate=.436, setbacks=0,
                    phase="enactment_phase_1", progress=.579, remaining_days=48) if enacting else None
    s = forecast(legitimacy=100, law_enactment=progress)
    group = "lawgroup_distribution_of_power"
    s.laws[group] = LawRow(group, "law_oligarchy", "寡头制", [])
    return game(dict(key="je_liberalism_1", instance_id="14988"), day="1853.11.1", dto=s)


@pytest.mark.parametrize("law", ["law_census_voting", "law_universal_suffrage"])
def test_liberalism_follows_one_active_legislative_path_without_duplicating(law):
    w = liberalism(law)
    other = item(w, "enact_law", law="law_universal_suffrage")
    p, data = review(w, Memory(), [other])
    row = data["entries"][0]
    assert row["feasibility"] == "in_progress" and not p.approved
    assert row["law_paths"][0]["selected"] == law and row["law_paths"][0]["remaining_days"] == 48
    assert row["law_paths"][0]["success"] == .035
    assert GD.name("laws", law) in row["reason"] and "48 天" in row["reason"]
    assert any(g["field"] == "any_interest_group" for g in row["gaps"])
    assert not any(g["code"] == "action" for g in row["gaps"])


def test_other_legislation_must_not_be_dropped_to_satisfy_an_or_branch():
    w = liberalism("law_professional_army")
    _, data = review(w, Memory())
    row = data["entries"][0]
    assert row["law_paths"][0]["status"] == "busy"
    assert "职业军队" in row["reason"] and row["decision"] == "defer"


@pytest.mark.parametrize("guard", ["cooldown", "blocked", "none"])
def test_or_branch_only_promotes_one_eligible_existing_candidate(guard):
    w = liberalism()
    allowed = replace(item(w, "enact_law", law="law_census_voting"), conflicts=("legislation",))
    preferred = replace(item(w, "enact_law", law="law_universal_suffrage"), conflicts=("legislation",),
                        priority=100, blocked="政治支持不足" if guard == "blocked" else "")
    memory = Memory(blocked={preferred.key: 30000} if guard == "cooldown" else {})
    p, data = review(w, memory, [allowed, preferred])
    expected = preferred if guard == "none" else allowed
    assert len(p.approved) == 1 and p.approved[0].key == expected.key
    row = data["entries"][0]
    assert row["law_paths"][0]["selected"] == expected.args["law"]
    assert len(row["actions"]) == 1 and row["actions"][0]["id"] == expected.key
    p, data = review(w, memory)
    assert not p.approved and data["entries"][0]["law_paths"][0]["status"] == "blocked"
    assert any(g["field"] == "law_choice" for g in data["entries"][0]["gaps"])


def test_multibranch_conditions_cannot_flatten_foreign_negative_or_conditional_laws():
    from agent.strategy.journal_conditions import Conditions
    w = liberalism()
    law = ["has_law_or_variant", "=", "law_type:law_universal_suffrage"]
    other = ["has_law_or_variant", "=", "law_type:law_census_voting"]
    check = Conditions(GD, w, {}, {}, [])
    supported = check.evaluate([["OR", "=", [law, other]]])
    assert supported.targets == (("law_choice", "law_universal_suffrage", "law_census_voting"),)
    for extra in (["any_country", "=", [other]], ["NOT", "=", [other]],
                  ["AND", "=", [other, ["is_at_war", "=", "no"]]]):
        result = check.evaluate([["OR", "=", [law, extra]]])
        assert not result.targets


def test_an_enacted_alternative_is_only_one_piece_of_the_resolution_evidence():
    memory = Memory()
    review(liberalism("law_census_voting"), memory, commit=True)
    group = "lawgroup_distribution_of_power"
    law = "law_census_voting"
    active = replace(liberalism(), date=Date(1853, 12, 1), laws={group: LawRow(group, law, "资格性选举制", [])})
    p, report = review(active, memory, commit=True)
    row = report["entries"][0]
    assert row["law_paths"][0]["status"] == "enacted"
    assert "已生效" in row["reason"] and row["decision"] != "await_resolution"
    assert not p.approved
    for m in (1, 2):
        gone = replace(active, date=Date(1854, m, 1), journal=dict(journal_entries=[]))
        _, report = review(gone, memory, commit=True)
    closed = report["closed"][0]
    assert closed["outcome"] == "law_path_active"
    assert closed["first_absence"]["observed_laws"] == [law]
    assert "仍待核实" in closed["reason"]
