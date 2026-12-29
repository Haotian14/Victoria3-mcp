"""Offline fiscal and market checks for small, conditional administrative upgrades."""

from dataclasses import replace

import pytest

from agent.game import Date
from agent.strategy import administration, construction, industry, production
from agent.strategy.config import profile
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from pipeline_support import world
from test_administration import ADMIN, CURRENT, GD, UNIVERSITY
from test_reform_planning import available
from test_strategy import _row


MILL = "building_paper_mill"
TECHS = {"centralization", "central_archives", "manufacturies", "tech_bureaucracy"}


def situation():
    # Treasury and construction bills from 1855.12 on the journal branch.
    # The paper surplus, tax yields and the small states are synthetic.
    s, opt = available()
    s.date = Date(1855, 12, 1)
    s.country.update(
        income=624000, expenses=583852.08, balance=40147.92, money=17754885,
        construction=305.99, construction_used=305.99, government_construction_used=73.74,
        private_construction_used=232.25, construction_goods=308473.72, government_construction_goods=74336,
        investment_income=234134.64, queue_government=0, queue_private=9, private_allocation=.25,
        investment_pool=3000000, investment_pool_change=20000, government_goods=90000, bureaucracy=600)
    s.prices["paper"].update(buy=3000., sell=3000.)
    for st in s.states:
        st.tax_capacity, st.tax_capacity_usage = 100, 200
        st.taxation_revenue = 25000
        st.uncollected_tax_amount = 25000
        st.buildings[MILL] = _row(MILL)
        office = st.buildings[ADMIN]
        office.levels = 4
        office.wages_expense = 1200
        office.employed = 6000
        office.current_pms = (CURRENT, "pm_professional_bureaucrats", "pm_secular_bureaucrats")
    return s, opt


def case(s, opt, historic=None, **extra):
    w = world(s, researched=TECHS, options=[opt], **dict(dict(wars=[], plays=[]), **extra))
    prior = dict(date="1855.11.1", goods=historic if historic is not None else s.prices)
    f = derive(GD, w, prior)
    # The money available before public construction was smoothed over several
    # months. The unassigned construction slots were mostly lent to investors.
    if f.funding:
        f = replace(f, government_capacity=126., funding=replace(
            f.funding, public_flow=97708.2, unit=1058.52))
    return w, f


def orders(s, opt, **extra):
    w, f = case(s, opt, **extra)
    return production.administration_candidates(GD, w, f)


def test_reform_reserves_one_self_financing_whole_state_and_existing_paper_repricing():
    s, opt = situation()
    s.states[0].uncollected_tax_amount = 200
    w, f = case(s, opt)
    assert f.reform_target > 4500
    assert f.funding.public_flow - f.government_capacity * f.funding.unit < 0
    action, = production.administration_candidates(GD, w, f)
    assert action.args["state"] == 2 and action.args["reservation_source"] == "reform"
    # 4 office levels consume 40 more paper; the price rises 0.30 on all
    # existing government purchases and on the new 40.
    quote = 40 * 30 + .30 * (3000 + 40)
    item = intent(GD, w, action, "行政", 210)
    assert item.cost.weekly == pytest.approx(quote)
    assert "reform_paper" in item.conflicts
    assert not production.administration_candidates(GD, w, replace(f, reform_target=0.))


@pytest.mark.parametrize("issue", [
    "low_yield", "no_yield", "low_collected", "cash", "wages", "no_history", "old_price",
    "stale_revenue", "queue", "war", "staffing", "pending", "paper", "known_expansion",
])
def test_no_advance_spending_against_forecast_taxes_or_missing_information(issue):
    s, opt = situation()
    kw = {}
    if issue in ("low_yield", "no_yield", "low_collected", "wages", "staffing", "known_expansion"):
        for st in s.states:
            if issue == "low_yield":
                st.uncollected_tax_amount = 1000
            if issue == "no_yield":
                st.uncollected_tax_amount = None
            if issue == "low_collected":
                st.taxation_revenue = 100
            if issue == "wages":
                st.buildings[ADMIN].financials_complete = False
            if issue == "staffing":
                st.buildings[ADMIN].employment = .6
            if issue == "known_expansion":
                st.buildings[ADMIN].queued = 1
    if issue == "cash":
        s.country.update(money=500000000, balance=-1)
    if issue == "no_history":
        kw["historic"] = {}
    if issue == "old_price":
        kw["historic"] = {"paper": dict(s.prices["paper"], price=38)}
    if issue == "stale_revenue":
        s.country.update(government_construction_used=120, balance=100000)
    if issue == "queue":
        s.country["queue_government"] = 1
    if issue == "war":
        kw["wars"] = [dict(name="defending")]
    if issue == "paper":
        s.prices["paper"].update(price=36.48, buy=3626.5, sell=2814.9)
    if issue == "pending":
        s.government_queue = [dict(state_id=1, building=MILL, under_construction=True)] * 5
        s.country["queue_government"] = len(s.government_queue)
    assert not orders(s, opt, **kw)


def test_vacancies_and_queue_use_headroom_but_cannot_authorize_a_law():
    s, opt = situation()
    st = s.states[0]
    row = st.buildings[ADMIN]
    row.queued, row.employment = 1, .90
    campus = st.buildings[UNIVERSITY] = _row(UNIVERSITY, 2, employment=.5)
    campus.current_pms = ("pm_scholastic_education",)
    campus.wages_expense, campus.queued = 100, 2
    s.prices["paper"].update(buy=3540, price=34.05)
    w, f = case(s, opt)
    pending = administration.pipeline(GD, w)
    assert pending.bureaucracy == pytest.approx(70)
    assert pending.paper == pytest.approx(29)
    assert pending.payroll == pytest.approx(1200 / 9 + 100)
    assert administration.paper_room(GD, w, f) == pytest.approx(31)
    policy = profile(w)["industrialization"]["administration_upgrade"]
    full = administration.reform_budget(GD, w, f, pending, policy)
    assert full > 0 and not production.administration_candidates(GD, w, f)
    assert administration.reform_budget(GD, w, f, replace(pending, payroll=40000), policy) == 0
    assert administration.paper_room(GD, w, replace(f, previous_prices={"paper": dict(
        s.prices["paper"], buy=3600.)})) == 0


def test_1855_paper_shortage_funds_one_feasible_paper_site_before_conversions():
    s, opt = situation()
    s.prices["paper"].update(price=36.48, buy=3626.5, sell=2814.9)
    s.prices["wood"].update(price=25.87, buy=15500, sell=12200)
    s.states[0].isolated = True
    w, f = case(s, opt)
    assert administration.paper_room(GD, w, f) == 0
    supply = industry.forecast(GD, w, TECHS, set(), f)
    assert supply.starter_states == {MILL: s.states[1].id} and supply.paper_priority > 230
    jobs = construction.candidates(GD, w, w.researched, w.costs, f)
    assert [d.args["state"] for d in jobs if d.args["goal"] == "改革供纸"] == [s.states[1].id]
    assert not production.administration_candidates(GD, w, f)
    assert not industry.forecast(GD, w, TECHS, set(), replace(f, reform_target=0.)).paper_priority


@pytest.mark.parametrize("issue", ["already_queued", "labor", "expensive_wood", "wages",
                                   "hiring", "profit", "inactive", "solved", "unknown", "wood_in_use"])
def test_no_additional_priority_when_paper_is_unneeded_unstaffable_or_unprofitable(issue):
    s, opt = situation()
    s.prices["paper"].update(price=36.48, buy=3626.5, sell=2814.9)
    if issue == "already_queued":
        s.states[0].buildings[MILL].queued = 1
    if issue == "expensive_wood":
        s.prices["wood"]["price"] = 70
    if issue == "solved":
        s.prices["paper"].update(price=30, sell=3600)
    if issue == "unknown":
        s.prices["paper"]["sell"] = None
    if issue == "wood_in_use":
        s.prices["wood"].update(buy=1000, sell=670)
        s.states[0].buildings[construction.SECTOR].queued = 1
    for st in s.states:
        if issue == "labor":
            st.unemployed = 0
        if issue == "wages":
            for b in st.buildings.values():
                b.wage_rate = 3500
        if issue in ("profit", "hiring", "inactive"):
            b = st.buildings[MILL] = _row(MILL, 8, employment=.6 if issue == "hiring" else 1.)
            b.current_pms = ("pm_pulp_pressing",)
            b.earnings = -500 if issue == "profit" else 1
            b.can_queue = issue != "inactive"
    w, f = case(s, opt)
    assert industry.forecast(GD, w, TECHS, set(), f).paper_priority == 0
