"""Qing school, healthcare and legislative-capacity regressions from qing-peace."""
from dataclasses import replace

import pytest

from agent.game import Date
from agent.memory import Memory
from agent.observe import IGRow, InstitutionRow, LawRow
from agent.strategy import administration, construction, institutions, petitions, plan
from pipeline_support import world
from test_petitions import bill, petition, request
from test_qing_late import ECONOMY, GD
from test_reform_planning import budgeted_offices


SCHOOL = bill("law_public_schools")
HEALTH = bill("law_public_health_insurance")
POLICE = bill("law_dedicated_police", success=.37, advance=.63, stall=0, debate=0)
LABOR = bill("law_right_to_associate", success=.04, advance=0, stall=.78, debate=.18)
TECHS = {"centralization", "central_archives"}
ADMIN = construction.ADMIN


def services(**country):
    s, _ = budgeted_offices()
    s.country.update(bureaucracy=1000, bureaucracy_income=22000, institutions=0, institution_level_cost=-4500,
                     literacy=.28, sol=8.5, rank_name="未受认可的主要政权", tax_waste_amount=120)
    s.country.update(country)
    s.institution_details, s.institutions = {}, []
    for key in ("law_interventionism", "law_no_schools", "law_no_health_system", "law_no_police", "law_guild_system"):
        group = GD.laws[key]["group"]
        s.laws[group] = LawRow(group, key, key, [])
    for state in s.states:
        state.tax_waste_amount = 40
    return s


def activate(s, opt=SCHOOL, name="教育", level=1, **changes):
    s.laws[opt.group] = LawRow(opt.group, opt.key, opt.name, [])
    s.institutions.append(name)
    row = InstitutionRow(name, level, 0, 5, 0., 1., [1, 2, 3, 4, 5], False)
    s.institution_details[name] = replace(row, **changes)
    s.country["institutions"] += abs(s.country["institution_level_cost"]) * level


def review(s, *options, previous=None, **kwargs):
    w = world(s, **{"researched": TECHS, "options": options, "wars": [], "plays": [], **kwargs})
    memory = Memory(previous=previous or {"date": "1850.12.1", "goods": s.prices})
    return w, plan.prepare(GD, w, memory)


def picks(p, *kinds):
    return [i for i in p.approved if i.kind in kinds]


def test_1921_slow_unrelated_first_bill_does_not_hide_affordable_reform_preparation():
    s = services(bureaucracy=511.71, institution_level_cost=-5217, literacy=.345)
    activate(s, available_levels=[1])
    activate(s, bill("law_wage_subsidies"), "社会保障", available_levels=[1])
    s.country["institutions"] = 10694.27
    w, p = review(s, LABOR, POLICE, HEALTH)
    assert p.facts.reform_basis[0] == HEALTH.key
    assert p.facts.reform_target == p.facts.bureaucracy_target == 5717
    assert not picks(p, "enact_law", "set_institution")
    projects = construction.candidates(GD, w, w.researched, w.costs, p.facts)
    office, = [i for i in projects if i.args["building"] == ADMIN]
    assert office.args["goal"] == "改革行政" and office.args["weekly_reservation"] > 0
    assert office.args["state"] == 3  # Highest observed recoverable taxes.
    assert any(i.args["building"] == construction.SECTOR for i in picks(p, "build"))
    assert institutions.level_cost(w, "教育") == pytest.approx(5477.27)


@pytest.mark.parametrize("case", ["paper", "tax_yield", "queued", "not_staffed", "no_history"])
def test_voluntary_preparation_cannot_bypass_priced_office_checks(case):
    s = services()
    if case == "paper":
        s.prices["paper"].update(price=36.53)
    if case == "queued":
        s.states[0].buildings[ADMIN].queued = 1
    if case == "tax_yield":
        for state in s.states:
            state.uncollected_tax_amount = None
    if case == "not_staffed":
        for state in s.states:
            state.buildings[ADMIN].employment = .8
    w, p = review(s, LABOR, SCHOOL, previous={"sol": 8.5} if case == "no_history" else None)
    assert p.facts.reform_target == 5000
    projects = construction.candidates(GD, w, w.researched, w.costs, p.facts)
    assert not [i for i in projects if i.args["building"] == ADMIN]
    assert any(i.args["building"] == construction.SECTOR for i in projects)


@pytest.mark.parametrize("balance", [-100., 200.])
def test_administrative_deficit_or_low_buffer_remains_eligible_without_historical_prices(balance):
    s = services(bureaucracy=balance)
    w, p = review(s, SCHOOL, previous={"sol": 8.5})
    projects = construction.candidates(GD, w, w.researched, w.costs, p.facts)
    assert any(d.args["goal"] == "行政" for d in projects)
    assert not picks(p, "enact_law", "set_institution")


def test_prepare_per_observation_reprice_during_other_bill_and_expire_without_a_cabinet_match():
    s = services()
    _, p = review(s, LABOR, HEALTH, SCHOOL)
    assert p.facts.reform_basis[0] == SCHOOL.key
    previous = {"reform_basis": list(p.facts.reform_basis)}
    s.country.update(law_enactment={"law": LABOR.key}, institution_level_cost=-4700)
    s.date = Date(1851, 4, 1)
    _, now = review(s, previous=previous)
    assert now.facts.reform_target == 5200 and now.facts.reform_basis == p.facts.reform_basis
    s.igs[0].in_gov = False
    assert not review(s, previous=previous)[1].facts.reform_basis
    s.igs[0].in_gov = True
    s.date = Date(1853, 1, 1)
    assert not review(s, previous=previous)[1].facts.reform_basis
    s.country["law_enactment"] = None
    assert not review(s, replace(SCHOOL, valid=False), previous=previous)[1].facts.reform_basis


def test_no_race_with_economic_reform_or_easy_police_bill():
    s = services(bureaucracy=5200, bureaucracy_income=17200)
    s.laws[ECONOMY].key = "law_traditionalism"
    _, p = review(s, LABOR, POLICE, SCHOOL, bill("law_interventionism"))
    assert p.facts.reform_basis[0] == "law_interventionism"
    assert [i.key for i in picks(p, "enact_law")] == ["law_interventionism"]
    s.laws[ECONOMY].key = "law_interventionism"
    _, p = review(s, LABOR, POLICE, HEALTH, SCHOOL)
    chosen, = picks(p, "enact_law")
    assert chosen.key == SCHOOL.key and chosen.cost.bureaucracy == 4500
    s.country.update(literacy=.52, sol=7.9)
    _, p = review(s, LABOR, POLICE, SCHOOL, HEALTH)
    assert [i.key for i in picks(p, "enact_law")] == [HEALTH.key]


def test_funded_active_service_takes_one_available_step_with_actual_cost():
    s = services(bureaucracy=5224)
    activate(s, name="Education")
    activate(s, HEALTH, "Health System")
    s.country["institutions"] = 9225
    w, p = review(s)
    assert not picks(p, "set_institution")
    assert p.facts.reform_target == 5225
    s.country.update(bureaucracy=5225)
    w, p = review(s)
    step, = picks(p, "set_institution")
    assert step.args == {"institution": "Education", "level": 2, "estimated_bureaucracy_cost": 4725}
    assert step.cost.bureaucracy == 4725
    s.institution_details["Education"].level = 3
    assert institutions.action_block(s, step.decision)  # Never downgrade a higher live reading.
    s.country.update(literacy=.62, bureaucracy=11000)
    _, p = review(s)
    health, = picks(p, "set_institution")
    assert health.args["institution"] == "Health System" and health.args["level"] == 2
    s.country.update(sol=11.)
    assert not picks(review(s)[1], "set_institution")


@pytest.mark.parametrize("changes", [dict(changing=True, target=2), dict(changing=None), dict(target=2),
                                     dict(available_levels=None), dict(available_levels=[1, 3, 4]),
                                     dict(max_level=1), dict(max_level=None), dict(target=None)])
def test_no_repeat_or_jump_on_idle_uncertain_or_locked_levels(changes):
    s = services(bureaucracy=12000)
    activate(s, **changes)
    _, p = review(s)
    assert not picks(p, "set_institution") and not p.facts.reform_basis


@pytest.mark.parametrize("case", ["debt", "investment", "loss", "private_settlement", "waste", "famine",
                                   "unknown_tax", "unknown_cost", "war", "pending", "obligation"])
def test_optional_services_require_real_uncommitted_public_surplus(case):
    s = services(bureaucracy=12000, investment_pool=1_000_000_000)
    activate(s)
    kw = {}
    if case == "debt":
        s.country["credit_left"] = 5
    if case == "investment":
        s.country["investment_income"] = s.country["income"]
    if case == "private_settlement":
        s.country["investment_income"] = s.country["balance"] + 1
    if case == "loss":
        s.country["balance"] = -1
    if case == "waste":
        s.country["tax_waste_amount"] = 1500
        for state in s.states:
            state.tax_waste_amount = 500
    if case == "unknown_tax":
        s.states[0].tax_waste_amount = None
    if case == "unknown_cost":
        s.country["institution_level_cost"] = None
    if case == "war":
        kw["wars"] = [dict(name="defense")]
    if case == "famine":
        s.states[0].famine = True
    if case == "pending":
        activate(s, HEALTH, "卫生系统", changing=True, target=2)
    if case == "obligation":
        kw["journal"] = {"journal_entries": [petition()]}
    w, p = review(s, **kw)
    assert not picks(p, "set_institution") and not p.facts.reform_target
    if case != "obligation":
        assert not administration.service_surplus(w, p.facts)


def test_existing_pledge_protects_health_bill_against_new_competing_institution():
    s = services(bureaucracy=5100)
    entry = petition(status=f"士大夫请愿通过{HEALTH.name}。", timeout_days=1500)
    w, p = review(s, HEALTH, SCHOOL, POLICE, journal={"journal_entries": [entry]})
    assert p.facts.reform_basis[0] == HEALTH.key
    assert [i.key for i in picks(p, "enact_law")] == [HEALTH.key]
    ev = request()
    response = petitions.event_plan(w, ev, ev["options"])
    assert response["option"] == 8 and all("已有其他请愿" in r["reason"] for r in response["offers"])


def test_no_double_promise_of_single_administration_reserve_or_wartime_schooling():
    s = services(bureaucracy=5500)
    s.country["law_enactment"] = dict(law=HEALTH.key, phase_number=2, success=.65, advance=.2)
    ev = request()
    ev["options"][-1]["enabled"] = False
    options = [replace(SCHOOL, valid=False, why_not="大清已经在制定公共医疗保险")]
    w = world(s, options=options, wars=[])
    reply = petitions.event_plan(w, ev, ev["options"])
    assert reply["option"] == 8 and "9,500" in reply["offers"][0]["reason"]
    s.country["bureaucracy"] = 10000
    assert petitions.choose(world(s, options=options, wars=[]), ev, ev["options"]) == 4
    s.country.update(bureaucracy=988.45, balance=-11185.86, institution_level_cost=-4505, conflict=True)
    s.country["law_enactment"] = dict(law="law_census_voting", phase_number=1, success=.22, advance=.059)
    s.laws["lawgroup_distribution_of_power"] = LawRow("lawgroup_distribution_of_power", "law_autocracy", "", [])
    reply = petitions.event_plan(world(s, options=options), ev, ev["options"])
    assert reply["option"] == 8
    assert all(text in reply["offers"][0]["reason"] for text in ("冲突", "5,005", "988"))


def test_enacting_bill_does_not_override_last_unity_point_or_stall_guard_for_new_promises():
    vote = bill("law_census_voting")
    s = services(fragile_unity=1)
    s.laws[vote.group] = LawRow(vote.group, "law_autocracy", "", [])
    s.country["law_enactment"] = dict(law=vote.key, phase_number=2, success=.2, advance=.1, stall=.2)
    ev = request()
    ev["options"][1]["enabled"] = False
    ev["description"] = f"士大夫请愿通过{vote.name}。"
    assert petitions.choose(world(s), ev, ev["options"]) == 8
    s.country["fragile_unity"] = 3
    assert petitions.choose(world(s), ev, ev["options"]) == 7
    s.country["law_enactment"]["stall"] = .7
    assert petitions.choose(world(s), ev, ev["options"]) == 8


def weak_cabinet():
    s = services(legitimacy=0, ruler_ig="士大夫", fragile_unity=4)
    power = "lawgroup_distribution_of_power"
    s.laws[power] = LawRow(power, "law_census_voting", "", [])
    s.igs = [IGRow(0, "士大夫", .498, False, False, -6, party="保守党", insurrectionary=False),
             IGRow(1, "儒生", .15, False, False, -4, party="保守党", insurrectionary=False),
             IGRow(2, "文人", .079, True, False, -8, party="自由党", insurrectionary=False)]
    return s


def test_1896_recover_zero_legitimacy_without_excluding_an_incumbent_or_splitting_a_party():
    s = weak_cabinet()
    _, p = review(s, SCHOOL)
    proposal, = picks(p, "reform_government", "enact_law")
    assert proposal.args["emergency_cabinet"] and proposal.args["members"] == [0, 1, 2]
    assert proposal.args["names"] == ["士大夫", "儒生", "文人"]
    for ig in s.igs:
        ig.in_gov = True
    s.country.update(legitimacy=80, bureaucracy=5100)
    _, p = review(s, SCHOOL)
    assert [i.key for i in picks(p, "reform_government", "enact_law")] == [SCHOOL.key]


@pytest.mark.parametrize("case", ["unknown_party", "unknown_ruler", "unknown_rebellion", "revolt", "furious",
                                   "split", "over_limit", "weak", "critical_unity", "promised", "war", "busy"])
def test_no_speculative_cabinet_rescue(case):
    s = weak_cabinet()
    kw = {}
    if case == "unknown_party":
        s.igs[1].party = None
    if case == "unknown_ruler":
        s.country["ruler_ig"] = None
    if case == "unknown_rebellion":
        s.igs[1].insurrectionary = None
    if case == "revolt":
        s.igs[1].insurrectionary = True
    if case == "furious":
        s.igs[0].approval = -10
    if case == "split":
        s.igs[1].party = s.igs[-1].party
    if case == "over_limit":
        s.igs.append(IGRow(3, "军队", .1, False, False, 2, party="保守党", insurrectionary=False))
    if case == "weak":
        s.igs[0].clout = .19
    if case == "critical_unity":
        s.country["fragile_unity"] = 1
    if case == "promised":
        kw["journal"] = {"journal_entries": [petition()]}
    if case == "war":
        kw["wars"] = [dict(name="war")]
    if case == "busy":
        s.country["law_enactment"] = {"law": LABOR.key}
    _, p = review(s, SCHOOL, **kw)
    assert not picks(p, "reform_government", "enact_law")
