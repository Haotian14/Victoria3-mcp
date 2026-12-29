"""Actionable and deliberately unresolved journal scripts on frozen snapshots."""
from dataclasses import replace

import pytest

from agent.game import Date
from agent.memory import Memory
from agent.observe import InstitutionRow, LawRow
from agent.strategy import journal
from agent.strategy.journal_conditions import Conditions, catalog
from test_journal_manager import GD, OPIUM, RECOGNITION, game, item, record_applied, review
from test_qing import forecast
from test_strategy import _row


def check(world, *clauses):
    return Conditions(GD, world, {}, {}, []).evaluate(clauses)


def test_logic_never_treats_foreign_conditional_or_negative_tech_as_a_domestic_order():
    w = game()
    tech = ["has_technology_researched", "=", "railways"]
    direct = check(w, tech)
    assert direct.met is False and direct.targets == (("tech", "railways"),)
    for wrapper in ("NOT", "any_country", "c:GBR", "scope:target", "ruler"):
        assert not check(w, [wrapper, "=", [tech]]).targets
    blocked = check(w, ["trigger_if", "=", [["limit", "=", [["has_variable", "=", "unknown"]]], tech]])
    assert blocked.met is None and not blocked.targets
    met = check(w, ["OR", "=", [tech, ["always", "=", "yes"]]])
    assert met.met and not met.targets


def test_partial_state_coverage_does_not_establish_ambiguous_percentages():
    s = forecast()
    for n, region in enumerate(s.states):
        region.buildings["building_urban_center"] = _row("building_urban_center", 10 if n == 0 else 5)
    key = "je_urbanization_events_2"
    rules = catalog()["entries"][key]["outcomes"][0]["trigger"]
    assert check(game(dto=s), *rules).met is True
    s.states[2].buildings["building_urban_center"].levels = 4
    w = game(dict(key=key), dto=s)
    assert check(w, *rules).met is False
    candidate = item(w, "build", state=3, building="building_paper_mill")
    _, report = review(w, Memory(), [candidate])
    assert report["entries"][0]["actions"][0]["id"] == candidate.key


def test_research_uses_actual_prerequisites_and_cannot_replace_an_active_slot():
    w = game(dict(key="je_increase_technology"))
    p, report = review(w, Memory())
    assert [i.kind for i in p.approved] == ["research"]
    chosen = p.approved[0].args["tech"]
    assert set(GD.techs[chosen]["requires"]) <= w.researched
    assert report["entries"][0]["decision"] == "act"
    assert not review(replace(w, researching="railways"), Memory())[0].approved
    assert not review(w, Memory(), urgent=True)[0].approved
    assert not review(replace(w, wars=[{"name": "conflict"}]), Memory())[0].approved


def test_recognition_shows_monthly_components_without_guessing_foreign_rankings():
    s = forecast(literacy=.16, rank=5)
    for law in ("law_slavery_banned", "law_traditionalism", "law_serfdom", "law_canton_system"):
        group = GD.laws[law]["group"]
        s.laws[group] = LawRow(group, law, law, [])
    w = game(dict(key=RECOGNITION, bars=[dict(value="0", max="200")]), dto=s)
    row = review(w, Memory())[1]["entries"][0]
    factor = row["progress_factors"][0]
    assert factor["observed_subtotal"] == -3
    assert any("gdp_ranking" in k for k in factor["missing"])
    assert not check(w, ["country_rank", ">=", "rank_value:great_power"]).met
    assert check(w, ["is_country_type", "=", "unrecognized"]).met


def test_generic_building_group_and_institution_objectives_use_observed_levels():
    s = forecast()
    for region in s.states:
        region.buildings["building_university"] = _row("building_university", 1)
    s.institution_details = {"教育": InstitutionRow("教育", 1, 2, 5, .2, 0)}
    w = game(dto=s)
    school = ["institution_investment_level", "=", [
        ["institution", "=", "institution_schools"], ["value", ">=", "2"]]]
    result = check(w, school)
    assert result.met is False and result.targets == (("institution", "教育"),)
    assert check(w, ["expanding_institution", "=", "institution_schools"]).met
    university = ["country_has_building_group_levels", "=", [
        ["type", "=", "bg_technology"], ["value", ">=", "3"]]]
    assert check(w, university).met
    national = check(w, ["any_scope_building", "=", [["is_building_type", "=", "building_university"],
                                                      ["level", ">=", "3"]]])
    assert national.met is False
    assert {t[-1] for t in national.targets} == {1, 2, 3}


@pytest.mark.parametrize("good", ["steel", "paper", "grain"])
def test_import_target_requires_actual_subvention_and_affordable_price(good):
    key = f"je_set_up_{good}_import"
    s = forecast()
    s.prices[good] = dict(buy=100, sell=90, price=21, base=20)
    s.trade_policies = {good: {"Import": "TariffsNone"}}
    p, data = review(game(dict(key=key), dto=s), Memory())
    assert p.approved[0].args == dict(goods=good, side="Import", policy="SubventionsLow")
    assert p.approved[0].cost.weekly >= 1000
    assert data["entries"][0]["feasibility"] == "admitted"
    s.prices[good]["price"] = 29
    assert not review(game(dict(key=key), dto=s), Memory())[0].approved
    s.prices[good]["price"] = 22
    s.trade_policies[good]["Import"] = "SubventionsLow"
    p, data = review(game(dict(key=key), dto=s), Memory())
    assert not p.approved and data["entries"][0]["decision"] == "await_resolution"
    s.trade_policies[good]["Import"] = "TariffsNone"
    s.country["balance"] = 500
    assert not review(game(dict(key=key), dto=s), Memory())[0].approved


@pytest.mark.parametrize("event_key,kind", [("opium_wars.3", "complete"), ("opium_wars.4", "fail")])
def test_known_outcome_event_is_preserved_even_when_journal_already_disappeared(event_key, kind):
    memory = Memory()
    review(game(dict(key=OPIUM, instance_id="713")), memory, commit=True)
    event = dict(id=55, key=event_key)
    w = game(day="1836.1.19", events=[event])
    _, interim = review(w, memory, urgent=True, commit=True)
    assert interim["events"][0]["kind"] == kind and not interim["closed"]
    review(game(day="1836.2.1"), memory, commit=True)
    _, result = review(game(day="1836.3.1"), memory, commit=True)
    assert result["closed"][0]["outcome"] == kind + "_event_observed"


def test_same_outcome_event_is_not_assigned_to_two_identical_entries():
    memory = Memory()
    review(game(dict(key=OPIUM, instance_id="713"), dict(key=OPIUM, instance_id="714")), memory, commit=True)
    _, data = review(game(day="1836.1.10", events=[dict(id=55, key="opium_wars.4")]), memory, urgent=True)
    assert not data["events"]


def test_new_instance_can_use_a_verified_button_without_replaying_the_previous_one(monkeypatch):
    from agent.strategy.config import profile_for_tag
    monkeypatch.setitem(profile_for_tag("CHI"), "opium_war", "continue_resistance")
    memory = Memory()
    ban = dict(name="禁止鸦片贸易", possible=True, cost=0)
    w = game(dict(key=OPIUM, instance_id="10", buttons=[ban]),
             dict(key=OPIUM, instance_id="11", buttons=[ban]), country={"opium_target": True})
    first = item(w, "journal", entry=OPIUM, button=ban["name"], instance_id="11")
    p, _ = review(w, memory, [first])
    record_applied(memory, p)
    other = item(w, "journal", entry=OPIUM, button=ban["name"], instance_id="10")
    p, _ = review(replace(w, date=Date(1836, 2, 1)), memory,
                  [replace(i, expires="1836.2.1") for i in (first, other)])
    assert [a.args["instance_id"] for a in p.approved] == ["10"]


def test_unknown_button_remains_deferred_with_explicit_effect_and_coverage_gaps():
    entry = dict(key="je_chinese_missions", instance_id="3",
                 buttons=[dict(name="驱逐基督教传教士", possible=True, desc="改变外交关系", cost=0)])
    w = game(entry)
    p, data = review(w, Memory())
    option = data["entries"][0]["options"][0]
    assert option["decision"] == "decline" and not p.approved
    assert "改变外交关系" in option["effects"]
    assert "外交" in data["entries"][0]["reason"]
