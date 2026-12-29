"""Household construction priorities, using real 1.15.3 market orders."""
from dataclasses import replace

import pytest

from agent import gamedata
from agent.game import Date
from agent.strategy import construction, living_standards
from agent.strategy.allocation import coordinate
from agent.strategy.config import Decision
from agent.strategy.intents import intent
from agent.strategy.facts import derive
from pipeline_support import world
from test_qing import forecast
from test_strategy import _row


GD = gamedata.get()
RICE, FISH, CLOTHES = "building_rice_farm", "building_fishing_wharf", "building_textile_mill"
FOOD, RANCH = "building_food_industry", "building_livestock_ranch"

# qing-journal, 1852.12 and 1853.1. Rows are (price, buy, sell).
MARKET = {
    "grain": ((21.84, 23036, 20514), (21.78, 22989, 20539)),
    "meat": ((50.75, 5551, 2888), (50.46, 5578, 2921)),
    "fruit": ((45.27, 4834, 2880), (44.81, 4841, 2919)),
    "groceries": ((52.5, 3634, 1635), (52.5, 3622, 1636)),
    "fish": ((24.43, 2125, 1641), (24.15, 2142, 1678)),
    "clothes": ((40.50, 7449, 5079), (40.35, 7426, 5085)),
    "fabric": ((17.19, 6712, 7969), (17.18, 6724, 7987)),
}


def scene(*jobs):
    s = forecast(sol=8.17, bureaucracy=170, balance=30000)
    s.date = Date(1853, 1, 1)
    old = {}
    for key, prices in MARKET.items():
        for market, (p, buy, sell) in zip((old, s.prices), prices):
            market[key] = dict(price=p, buy=buy, sell=sell, base=GD.goods[key]["cost"])
    for st in s.states:
        st.buildings.clear()
    for key in jobs:
        s.states[0].buildings[key] = _row(key, 4, wage=400)
    return s, {"date": "1852.12.1", "goods": old}


def rank(s, prior, **overrides):
    w = world(s, researched={"enclosure", "manufacturies", "steelworking", "shaft_mining", "lathe"})
    f = replace(derive(GD, w, prior), **overrides)
    return w, f, construction.candidates(GD, w, w.researched, w.costs, f)


def selected(s, prior, **overrides):
    return [d.args["building"] for d in rank(s, prior, **overrides)[2]
            if d.args["goal"].startswith("民生保供")]


@pytest.mark.parametrize("key", [CLOTHES, FISH, RICE])
def test_persistent_shortage_changes_the_portfolio_not_the_budget(key):
    s, previous = scene(key, construction.MINE)
    assert not selected(s, {})
    w, f, jobs = rank(s, previous)
    assert jobs[0].args["building"] == key
    assert selected(s, previous) == [key]
    plan = coordinate(GD, w, f, (intent(GD, w, d, "建造", d.score) for d in jobs))
    assert plan.approved[0].args["building"] == key
    assert max(plan.ledger["construction"]["government_by_week"]) <= f.government_capacity
    s.country["money"] = 0
    assert not rank(s, previous)[2]


def test_only_one_promotion_and_none_during_existing_household_work_or_fiscal_pressure():
    s, prior = scene(CLOTHES, FISH, RICE, RANCH, FOOD)
    assert len(selected(s, prior)) == 1
    assert not selected(s, prior, tax_waste=.06)
    assert not selected(s, prior, government_capacity=45)
    assert not selected(s, prior, grain_at_risk=9000)
    assert not selected(s, prior, distress=False)
    s.government_queue = [dict(building=FISH, state_id=1)]
    assert not selected(s, prior)


def test_short_spike_shallow_market_and_cheap_substitutes_do_not_get_promoted():
    s, prior = scene(CLOTHES)
    assert not selected(s, {**prior, "date": "1852.10.1"})
    prior["goods"]["clothes"].update(price=29, sell=9000)
    assert not selected(s, prior)
    s, prior = scene(CLOTHES)
    s.prices["clothes"].update(price=52.5, buy=50, sell=10)
    assert not selected(s, prior)
    s, prior = scene(RANCH)
    assert selected(s, prior) == [RANCH]
    s.prices["grain"].update(price=8, sell=46000)
    assert not selected(s, prior)


def test_private_extensions_and_open_jobs_count_as_upcoming_output():
    s, prior = scene(FISH)
    assert selected(s, prior) == [FISH]
    other = s.states[1].buildings[FISH] = _row(FISH, 20, can_queue=False)
    other.queued = 20
    assert not selected(s, prior)
    other.queued, other.employment = 0, .05
    assert not selected(s, prior)


@pytest.mark.parametrize("changes", [
    {"employment": .4}, {"financials_complete": False}, {"wages_expense": 1000, "earnings": 700},
    {"wage_rate": 9000}, {"subsidized": True}, {"queued": 1},
])
def test_no_extra_priority_for_idle_or_losing_plants(changes):
    s, prior = scene(CLOTHES)
    row = s.states[0].buildings[CLOTHES]
    for k, value in changes.items():
        setattr(row, k, value)
    assert not selected(s, prior)


def test_grain_deficit_blocks_food_processing_and_full_rice_paddies_protect_jobs():
    s, prior = scene(FOOD, RANCH)
    assert FOOD not in {d.args["building"] for d in rank(s, prior)[2]}
    rice = "building_subsistence_rice_farm"
    s.states[0].buildings[rice] = _row(rice, 100, employed=1_000_000)
    assert not selected(s, prior)
    s.prices["grain"].update(buy=19000, sell=22400, price=17.5)
    assert selected(s, prior) == [FOOD]


def test_supply_check_prices_known_method_and_pending_construction():
    s, prior = scene(CLOTHES)
    s.prices["fabric"].update(buy=1260, sell=1000, price=23.9)
    assert selected(s, prior) == [CLOTHES]
    key = construction.SECTOR
    s.states[1].buildings[key] = _row(key, can_queue=False)
    s.states[1].buildings[key].queued = 1
    assert not selected(s, prior)
    s.states[1].buildings[key].queued = 0
    s.states[0].buildings[CLOTHES].current_pms = ("pm_sewing_machines",)
    assert not selected(s, prior)


@pytest.mark.parametrize("key,goal", [
    (construction.ADMIN, "改革行政"), ("building_paper_mill", "改革供纸"),
    (construction.ADMIN, "行政"), (construction.LOGGING, "原料 wood"),
    (construction.MINE, "框架备料 iron"), ("building_sulfur_mine", "补齐工业投入"),
])
def test_urgent_projects_retain_priority_but_low_rank_producers_do_not_veto(key, goal):
    s, prior = scene(CLOTHES)
    s.country["bureaucracy"] = -100
    s.prices["wood"].update(buy=13500)
    w, f, _ = rank(s, prior, reform_target=4500)

    def score(priority, reason):
        projects = [
            Decision("build", dict(state=1, building=key, goal=reason), score=priority),
            Decision("build", dict(state=1, building=CLOTHES, goal="民生 clothes"), score=100),
        ]
        return living_standards.prioritize(GD, w, f, projects, {1: 400}, 400, {})[1].score

    assert 100 < score(245, goal) < 245
    assert score(40, "产业") > 245
    assert not selected(s, prior, previous_prices=None)
    assert set(living_standards.PRODUCTS) <= GD.buildings.keys()
