"""1.15 frontier evidence, including adverse or incomplete observations.

The 1859/1875 journals omit icon and control readings. Supplemental fields
in these fixtures are scenarios, not asserted historical observations.
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent import executor, readback
from agent.actions import ActionResult, Actions, ActionStatus, WARS
from agent.strategy import defense, diplomacy, operations
from agent.strategy.config import Decision
from agent.strategy.intents import intent
from pipeline_support import live, prepare, world
from test_defense import PLAY, mobilized, setting, unit
from test_qing import forecast
from test_wartime import Coalition


def icon(key):
    return f"gfx/interface/icons/war_goals/{key}.dds"


def offer(leader="RUS"):
    goal, mirror = (("归还阿尔泰", "征服阿尔泰") if leader == "RUS" else ("独立", "使朝鲜成为朝贡国"))
    demand, recovery = (("return_state", "conquer_state") if leader == "RUS"
                        else ("independence", "make_tributary"))
    allies = [leader, "FIN" if leader == "RUS" else "JAP"]
    loss = dict(name=goal, side="Initiator", holder=leader, target="CHI", executed=True,
                timer=True, article=False, icon=icon(demand))
    claim = dict(name=mirror, holder="CHI", target=leader, executed=False, article=False,
                 icon=icon(recovery), enforceable=True, contested=False, enforcement=0.)
    return dict(name=leader + "-大清战争", index=0, support=0., duration_days=730, leader=True,
                negotiable=True, white_draft=False, white_peace=True, no_losses=True, stalemate=False,
                targeted=True, enforced_by_timer=True, would_accept=True, would_white=True,
                attackers=[dict(tag=t, support=100., negotiator=t == leader) for t in allies],
                defenders=[dict(tag="CHI", support=0., negotiator=True), dict(tag="TIB", negotiator=False)],
                proposer=leader, peace_offered=True, must_ratify=True, accepted=False, settlement_clear=False,
                confirmed_loss=True, hostile_port=False, treaty_ports={t: [] for t in allies},
                port_audit={t: dict(tag=t, count=3) for t in allies}, shared_regions=[],
                investment_rights=[], goals=[dict(claim, side="Defenders", pressed=False)],
                timer_goals=[loss, dict(claim, side="Target", timer=False)], losses=[goal],
                pressed_goals=[], executed_against_player=[], settlement_blockers=[],
                settlement_error="针对本国的战争目标已兑现 " + goal)


def decisions(w, kind="white_peace"):
    return [d for d in defense.responses(w) if d.kind == kind]


@pytest.mark.parametrize("leader", ["RUS", "KOR"])
def test_post_loss_white_is_labeled_as_damage_control_only(leader):
    row = offer(leader)
    w = setting(wars=[row])
    d, = decisions(w)
    assert row["settlement_clear"] is False and row["no_losses"] is True
    assert d.args["command"] == "accept" and d.args["losses"] == row["losses"]
    assert "止损" in d.why and "无已兑现损失" not in d.why
    assert d.args["loss_evidence"] == defense.loss_evidence(row)
    assert not decisions(setting(wars=[row, dict(row, name="other")]))
    assert not decisions(setting(wars=[row], invasions=[dict(ended=False)]))
    assert not decisions(world(forecast(opium_target=True), wars=[row], plays=[]))


@pytest.mark.parametrize("change", [
    {"name": "分离战争"}, {"no_losses": False}, {"white_peace": False}, {"opponent_mobilized": 0, "leader": False},
    {"duration_days": None}, {"duration_days": 179}, {"settlement_blockers": None}, {"confirmed_loss": False},
    {"pressed_goals": ["归还吉林北部"]}, {"enforced_by_timer": None}, {"investment_rights": [{"target": "FIN"}]},
    {"shared_regions": [{"name": "广东东部"}]}, {"hostile_port": True}, {"proposer": "FIN"},
    {"peace_offered": False}, {"accepted": True}, {"targeted": False}, {"port_audit": {}},
    {"would_accept": False}, {"would_white": False}, {"must_ratify": False}, {"losses": []},
    {"executed_against_player": [{"name": "割地"}]}, {"settlement_blockers": ["无法核实投资权"]},
    {"timer_goals": []}, {"goals": []}, {"treaty_ports": {"RUS": [], "FIN": [{"state": "香港"}]}},
])
def test_never_normalize_unknown_or_new_concessions(change):
    assert not decisions(setting(wars=[dict(offer(), **change)]))


@pytest.mark.parametrize("field,index,change", [
    ("attackers", 1, {"negotiator": True}), ("attackers", 0, {"support": 24}),
    ("attackers", 1, {"tag": "CHI"}), ("defenders", 0, {"negotiator": False}),
    ("timer_goals", 0, {"icon": icon("take_treaty_port")}), ("timer_goals", 0, {"timer": False}),
    ("timer_goals", 0, {"target": "TIB"}), ("timer_goals", 0, {"holder": "FIN"}),
    ("timer_goals", 0, {"article": True}), ("timer_goals", 1, {"target": "FIN"}),
    ("timer_goals", 1, {"contested": True}), ("timer_goals", 1, {"enforcement": 2}),
    ("timer_goals", 1, {"name": "其他州"}), ("goals", 0, {"pressed": True}),
    ("goals", 0, {"enforcement": None}), ("goals", 0, {"enforcement": .01}),
    ("goals", 0, {"icon": ""}), ("goals", 0, {"article": None}), ("goals", 0, {"contested": True}),
])
def test_participants_timer_goals_and_active_mirrors_must_all_match(field, index, change):
    row = offer()
    row[field][index].update(change)
    assert not decisions(setting(wars=[row]))


def test_korea_at_44_support_cannot_abandon_recovery():
    row = offer("KOR")
    row["support"] = row["defenders"][0]["support"] = 44.7
    assert not decisions(setting(wars=[row]))


class FrontierReadings(Coalition):
    enemies = ("RUS", "FIN")
    proposer = "RUS"

    def rows(self, name, fields, path=None):
        if name == WARS:
            assert "War.GetDurationDays" in fields
            return [["俄罗斯-大清战争", "1", "1", "0", "1", "1", "0", "1", "1", "1", "0", "1", "1", "730", "275"]]
        if name == "War.AccessDefenders":
            return [["CHI", "0", "1"]]
        if name == "War.GetAttackersWarGoals":
            return []
        extra = [icon("conquer_state"), "0", "1", "0", "0.00"]
        if name == "War.GetDefendersWarGoals":
            return [["征服阿尔泰", "RUS", "0", "CHI", *extra, "0"]]
        if name.endswith("GetAllWarGoalsOfInitiatorSide"):
            return [["归还阿尔泰", "CHI", "RUS", "1", "1", icon("return_state"), "0", "1", "1", "100"]]
        if name.endswith("GetAllWarGoalsOfTargetSide"):
            return [["征服阿尔泰", "RUS", "CHI", "0", "0", *extra]]
        return super().rows(name, fields, path)


def test_reading_adapter_distinguishes_historical_effect_from_today_offer():
    row, = Actions(FrontierReadings()).wars()
    assert row["settlement_clear"] is False and row["settlement_blockers"] == []
    assert row["opponent_mobilized"] == 275 and row["losses"] == ["归还阿尔泰"]
    assert row["goals"][0]["enforcement"] == 0 and row["goals"][0]["pressed"] is False
    assert decisions(setting(wars=[row]))


def test_same_opponent_different_land_between_checks_cannot_toggle_peace(monkeypatch):
    row = offer()
    w = setting(wars=[row])
    d, = decisions(w)
    changed = deepcopy(row)
    changed["losses"] = ["归还伊犁"]
    changed["timer_goals"][0]["name"] = changed["losses"][0]
    changed["timer_goals"][1]["name"] = changed["goals"][0]["name"] = "征服伊犁"
    a = Actions(object())
    sequence = iter(([row], [changed]))
    a.wars, a.plays, a.invasions = lambda: next(sequence), lambda: [], lambda i: []
    assert executor.defend(a, d, w).status == ActionStatus.BLOCKED
    live(monkeypatch, forecast())
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    record = dict(kind=d.kind, tag="CHI", date=str(w.date), args=d.args)
    a.wars = lambda: [dict(changed, accepted=True)]
    assert not readback.confirmed(a, record)
    a.wars = lambda: [dict(row, accepted=True)]
    assert readback.confirmed(a, record)


def garrison(**changes):
    return unit(**dict(dict(name="镶黄旗", regular=30., has_commander=False, general="",
                            hq="\x16\x16华北总部", mobilizing=False, traveling=False,
                            at_front=None, in_battle=False, invasion=False, organization=.5), **changes))


def recruits(**changes):
    return dict(dict(index=0, name="甲", rank="陆军准将"), **changes)


def staffing(**changes):
    fields = dict(formations=[garrison()], commander_recruitment=dict(roster=[], offers=[recruits()]),
                  wars=[], plays=[])
    fields.update(changes)
    return fields


def recruit_decision(w, pending=0):
    return [d for d in operations.military(w, SimpleNamespace(pending_bureaucracy=pending))
            if d.kind == "recruit_commander"]


def test_staffing_has_one_price_one_formation_and_no_cached_dispatch_index():
    snap = forecast(bureaucracy=660)
    extra = staffing(formations=[garrison(), garrison(index=1, name="乙营", regular=50., hq="华南总部")],
                     commander_recruitment=dict(roster=[], offers=[recruits(), recruits(index=1, name="乙", rank="陆军少将")]))
    w = world(snap, **extra)
    d, = recruit_decision(w)
    assert d.args["name"] == "甲" and d.args["formation"] == "镶黄旗"
    assert "index" not in d.args
    item = intent(None, w, d, "军事", 30)
    assert item.cost.bureaucracy == 10 and "formation:镶黄旗" in item.conflicts
    assert not recruit_decision(w, 1)
    assert not recruit_decision(w, None)
    assert len([i for i in prepare(snap, **extra).approved if i.kind == "recruit_commander"]) == 1


@pytest.mark.parametrize("change", [
    {"formations": [garrison(has_commander=True)]}, {"formations": [garrison(has_commander=None)]},
    {"formations": [garrison(in_battle=True)]}, {"formations": [garrison(traveling=True)]},
    {"formations": [garrison(regular=19)]}, {"formations": [garrison(at_front=True)]},
    {"formations": [garrison(mobilized=True, at_front=None)]},
    {"formations": [garrison(index=1)]}, {"formations": [garrison(), garrison(index=1)]},
    {"commander_recruitment": dict(roster=None, offers=[recruits()])}, {"commander_recruitment": None},
    {"commander_recruitment": dict(roster=[recruits()], offers=[recruits()])},
    {"commander_recruitment": dict(roster=[], offers=[recruits(), recruits(index=1)])},
    {"commander_recruitment": dict(roster=[], offers=[recruits(rank="海军准将")])},
    {"commander_recruitment": dict(roster=[], offers=[recruits(rank="陆军准将/海军准将？")])},
    {"commander_recruitment": dict(roster=[], offers=[recruits(rank="")])},
    {"commander_recruitment": dict(roster=[], offers=[recruits(name="")])},
    {"commander_recruitment": dict(roster=[], offers=[recruits(index=1)])},
    {"commander_recruitment": dict(roster=[recruits(index=i, name=str(i)) for i in range(8)], offers=[recruits()])},
])
def test_staffing_evidence_must_be_unique_complete_and_safe(change):
    assert not recruit_decision(world(forecast(bureaucracy=1200), **staffing(**change)))


@pytest.mark.parametrize("changes", [dict(bureaucracy=659), dict(bureaucracy=900, balance=0),
                                     dict(bureaucracy=900, interest=1), dict(bureaucracy=None)])
def test_peace_staffing_does_not_consume_missing_or_pending_bureaucracy(changes):
    assert not recruit_decision(world(forecast(**changes), **staffing()))


def test_recruit_requires_verified_assignment_not_a_higher_commander_count(monkeypatch):
    snap = forecast(bureaucracy=1200)
    w = world(snap, **staffing())
    d, = recruit_decision(w)
    live(monkeypatch, snap)
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    row = dict(kind=d.kind, args=d.args, tag="CHI", date=str(w.date))
    roster, units = [], [garrison()]
    a = SimpleNamespace(b=object(), wars=lambda: [], plays=lambda: [], formations=lambda: units)
    a.commanders = lambda offers=False: [recruits()] if offers else roster

    def issue(index, formation, verify):
        assert index == formation == 0 and verify() is False
        roster.append(recruits())
        assert verify() is None
        assert not readback.confirmed(a, row)
        units[0].update(general="乙", has_commander=True)
        assert verify() is None and not readback.confirmed(a, row)
        units[0].update(general="甲")
        assert verify() is True and readback.confirmed(a, row)
        return ActionResult(True, "已招募")

    a.recruit_commander = issue
    assert executor.defend(a, d, w).ok
    roster[0].update(rank="陆军少将")
    assert not readback.confirmed(a, row)
    assert executor.defend(a, d, w).status == ActionStatus.BLOCKED


def test_recruit_candidate_index_drift_is_a_veto_even_for_same_name():
    w = world(forecast(bureaucracy=900), **staffing())
    d, = recruit_decision(w)
    changed = [recruits(name="乙", rank="陆军上将"), recruits(index=1)]
    a = SimpleNamespace(wars=lambda: [], plays=lambda: [], formations=lambda: [garrison()],
                        commanders=lambda offers=False: changed if offers else [])
    assert executor.defend(a, d, w).status == ActionStatus.BLOCKED


def test_border_mobilization_keeps_strength_after_the_diplomatic_play_ends():
    row = dict(offer(), opponent_mobilized=275, peace_offered=False)
    w = setting(wars=[row])
    assert defense.strength_needed(w, defense.config(w), 373) == 373
    row["opponent_mobilized"] = None
    w = setting(wars=[row])
    assert defense.strength_needed(w, defense.config(w), 373) == pytest.approx(373 * .8)
    w = setting(plays=[dict(PLAY, initiator_tag="RUS", opponent_mobilized=196)],
                formations=[garrison(has_commander=True), garrison(index=1, name="乙营", hq="华南总部", regular=50)])
    assert decisions(w, "mobilize")[0].args["name"] == "镶黄旗"


def counter_world(advantage=35, **change):
    war = dict(offer("KOR"), support=75, peace_offered=False, confirmed_loss=False, enforced_by_timer=False,
               goals=[dict(side="Attackers", holder="KOR", target="CHI", icon=icon("independence"),
                           executed=False, article=False)])
    commanders = [dict(name=name, formation=name, at_front=True, front="朝鲜前线", advantage=advantage,
                       choices={"防御前线": 1, "推进前线": 2}) for name in ("甲", "乙")]
    units = [mobilized(name, **dict(dict(in_battle=False, traveling=False, invasion=False, at_front=True,
                                       organization=.9), **change)) for name in ("甲", "乙")]
    return setting(wars=[war], commanders=commanders, formations=units)


def test_advantage_allows_one_local_counter_to_interrupt_an_independence_timer():
    w = counter_world()
    rows = decisions(w, "commander_order")
    assert [d.args["order"] for d in rows] == ["推进前线", "防御前线"]
    assert rows[0].args["front"] == "朝鲜前线"
    assert not decisions(counter_world(in_battle=True), "commander_order")
    assert not decisions(counter_world(traveling=True), "commander_order")
    for w in (counter_world(advantage=None), counter_world(advantage=0), counter_world(organization=.5)):
        assert {d.args["order"] for d in decisions(w, "commander_order")} == {"防御前线"}


def test_frontier_contacts_need_a_valid_current_relationship_and_influence():
    row = dict(action="increase_relations", valid=True, active=False)
    def contacts(ours=True, influence=900, plays=()):
        w = world(forecast(influence=influence), wars=[], plays=plays,
                  partner_ranks={"RUS": 7, "KOR": 3}, partner_relations={"RUS": 49, "KOR": 10},
                  diplomacy={"RUS": [row], "KOR": [dict(row, our_subject=ours)]})
        return {d.args["country"]: d.score for d in operations.foreign(w, 0) if d.kind == "diplomacy"}
    assert contacts()["KOR"] > contacts()["RUS"]
    assert "KOR" not in contacts(ours=False)
    assert "KOR" not in contacts(plays=[dict(PLAY, initiator_tag="KOR")])
    assert not contacts(influence=349)


def test_invalid_frontier_tag_never_reaches_country_lookup(monkeypatch):
    monkeypatch.setattr(diplomacy, "profile", lambda snap: {
        "defense": {"frontier_partners": ["", "CHI", "KOR", "STATE_KOREA", None, "x", "a')"]}})
    assert diplomacy.frontier_partners(forecast()) == ("KOR",)


@pytest.mark.parametrize("status", ["independent", "missing", "wrong", "unknown", "active", "at_cap", "valid"])
def test_recheck_subject_before_improving_relations(status):
    sent = []

    def ref(tag):
        assert tag == "KOR"
        if status == "missing":
            raise ValueError("missing")
        return tag

    def read(query, path):
        assert path == [("KOR", 0)]
        if query == "[Country.GetTagName]":
            return "JAP" if status == "wrong" else "KOR"
        if ".IsSubjectOf(" in query:
            return {"independent": "0", "unknown": "\x01missing"}.get(status, "1")
        assert ".GetRelationsWith(" in query
        return "50" if status == "at_cap" else "10"

    row = dict(action="increase_relations", valid=True, active=status == "active")
    a = SimpleNamespace(b=SimpleNamespace(read=read), country_ref=ref, diplomatic_actions=lambda tag: [row],
                        diplomatic_action=lambda tag, action: sent.append((tag, action)) or ActionResult(True, action))
    d = Decision("diplomacy", dict(country="KOR", action="increase_relations"))
    result = executor.dispatch(a, d, forecast(influence=900))
    assert result.ok is (status == "valid")
    assert sent == ([("KOR", "increase_relations")] if status == "valid" else [])


def test_regular_floor_and_training_spend_follow_tension_and_existing_bills():
    def military(size, relation, balance=-10000, pending=None):
        army = [dict(name="甲", type="线列步兵", group="infantry", regular=size,
                     expected_regular=size, expected_conscripts=0)]
        snap = forecast(army_size=size, military_wages=40000, balance=balance)
        w = world(snap, wars=[], plays=[], army=army, partner_relations={"RUS": relation},
                  wages={"Military": "Low", "Government": "Medium"})
        facts = None if pending is None else SimpleNamespace(pending_weekly=pending, funding=None)
        return list(operations.military(w, facts))

    assert len([d for d in military(361, 50) if d.kind == "disband"]) == 1
    assert not [d for d in military(400, 16) if d.kind == "disband"]
    assert any(d.args == dict(which="Military", level="Medium") for d in military(400, 16, 15000, 2000))
    assert not [d for d in military(400, 16, 15000, 8000) if d.args.get("which") == "Military"]
