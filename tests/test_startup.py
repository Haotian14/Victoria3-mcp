"""Qing 1.15.3 startup supply and whole-state consumer regressions."""

import pytest

from agent import gamedata
from agent.memory import Memory
from agent.strategy import industry, materials, subsidies
from agent.strategy.facts import derive
from pipeline_support import world
from test_qing import forecast
from test_strategy import _row

GD = gamedata.get()
PAPER = "building_paper_mill"
MINE = "building_sulfur_mine"
STEEL = "building_steel_mill"
TOOLS = "building_tooling_workshop"
PUMP = "pm_atmospheric_engine_pump_building_sulfur_mine"
SULFITE = "pm_sulfite_pulping"
TECHS = {"mechanical_tools", "steelworking", "atmospheric_engine", "manufacturies", "shaft_mining"}


def chain(levels=3, *, buy=0, sell=.2, staffing=.01):
    s = forecast()
    s.prices["sulfur"] = dict(buy=buy, sell=sell, base=50, price=12.5)
    s.prices["coal"] = dict(buy=940, sell=740, base=30, price=37)
    s.prices["paper"] = dict(buy=3417, sell=2636, base=30, price=36.7)
    for state in s.states:
        state.buildings[PAPER] = _row(PAPER)
    b = s.states[0].buildings[PAPER]
    b.levels = levels
    b.current_pms = ("pm_pulp_pressing",)
    mine = s.states[0].buildings[MINE] = _row(MINE, 1, employment=staffing)
    mine.can_subsidize = True
    mine.current_pms = ("pm_picks_and_shovels_building_sulfur_mine",)
    return s


def simulate(s, memory=None):
    w = world(s, researched=TECHS, wars=(), plays=())
    facts = derive(GD, w)
    return (industry.forecast(GD, w, w.researched, set(), facts),
            list(subsidies.startup(GD, w, facts, memory or Memory())))


@pytest.mark.parametrize("buy,sell,staffing,starter", [
    (0, .2, .01, False),       # A viable new trial must remain possible.
    (4, 17.2, .85, True),      # Even full hiring cannot cover 34 orders.
    (8, 20.2, 1., True),
    (0, 20.2, 1., False),      # Actual 1853.6 switch.
])
def test_estimate_respects_the_same_155_limit_without_double_counting(buy, sell, staffing, starter):
    s = chain(buy=buy, sell=sell, staffing=staffing)
    mine = s.states[0].buildings[MINE]
    mine.subsidized = staffing > .5
    supply, trial = simulate(s)
    expected = sell + (1 - staffing) * 20
    assert industry.full_supply(GD, s, "sulfur", mine, TECHS, set()) == pytest.approx(expected)
    assert (PAPER in supply.starter_states) is starter
    if starter:
        assert supply.starter_states[PAPER] == s.states[1].id
        assert supply.need[PAPER] == 1
    if staffing < .5:
        assert trial[0].args["startup"] == "sulfur"
    if staffing == 1.:
        assert bool(materials.risk(s, {"sulfur": 30}, {})) is starter


def test_mine_cannot_sustain_four_levels_until_the_plant_adopts_a_pump():
    s = chain(levels=4)
    supply, trial = simulate(s)
    assert not trial and PAPER in supply.starter_states
    s.states[0].buildings[MINE].current_pms = (PUMP,)
    supply, trial = simulate(s)
    assert trial and not supply.starter_states
    s.prices["coal"]["sell"] = 0
    assert not simulate(s)[1]


@pytest.mark.parametrize("situation", ["mine_queue", "mill_queue", "mill_exists", "low_demand",
                                       "wood_shortage", "isolated", "unemployed", "unknown"])
def test_no_duplicate_or_unaffordable_small_paper_mill(situation):
    s = chain(4)
    if situation == "mine_queue":
        s.states[0].buildings[MINE].queued = 1
    if situation == "mill_queue":
        s.states[1].buildings[PAPER].queued = 1
    if situation == "mill_exists":
        s.states[1].buildings[PAPER].levels = 1
        s.states[1].buildings[PAPER].employment = .05
    if situation == "low_demand":
        s.prices["paper"]["buy"] = 2637
    if situation == "wood_shortage":
        s.prices["wood"]["sell"] = 400
    if situation == "isolated":
        for st in s.states[1:]:
            st.isolated = True
    if situation == "unemployed":
        for st in s.states[1:]:
            st.unemployed = 0
    if situation == "unknown":
        s.prices["sulfur"]["sell"] = None
    assert not simulate(s)[0].starter_states


def test_no_trial_when_the_smallest_buyer_is_still_under_cooldown():
    s = chain()
    key = f"pm:{s.states[0].id}:{PAPER}"
    assert not simulate(s, Memory(blocked={key: s.date.year * 12 + 8}))[1]
    assert simulate(s, Memory(blocked={key: s.date.year * 12}))[1]


def test_only_actual_profitable_demand_ends_trial_early_but_the_deadline_is_firm():
    s = chain(buy=8, sell=20.2, staffing=1)
    mine = s.states[0].buildings[MINE]
    mine.subsidized = True
    mine.earnings = 100
    record = dict(good="sulfur", state=s.states[0].id, building=MINE, month=s.date.year * 12)
    memory = Memory(startup_subsidies={"x": record})
    assert not simulate(s, memory)[1]
    s.states[0].buildings[PAPER].current_pms = (SULFITE,)
    assert not simulate(s, memory)[1][0].args["on"]
    mine.earnings = -100
    record["month"] -= 5
    assert not simulate(s, memory)[1][0].args["on"]


def test_steel_trial_requires_a_viable_whole_state_tool_customer():
    s = forecast()
    s.prices.update(coal=dict(price=35, sell=800, buy=700, base=30),
                    steel=dict(price=12.5, sell=.65, buy=0, base=50))
    st = s.states[0]
    producer = st.buildings[STEEL] = _row(STEEL, 1, employment=.01)
    producer.can_subsidize = True
    buyer = st.buildings[TOOLS] = _row(TOOLS, 3)
    buyer.current_pms = ("pm_pig_iron",)
    s.prices["tools"].update(buy=1781.2, sell=1671.9)
    assert simulate(s)[1][0].args["startup"] == "steel"
    assert industry.consumer_viable(GD, s, buyer, "pm_steel")
    buyer.queued = 3
    assert not simulate(s)[1]  # 6x20 exceeds 65x1.55.
    buyer.queued = 0
    s.prices["tools"].update(buy=200, sell=245)
    assert not simulate(s)[1]
    assert not industry.consumer_viable(GD, s, buyer, "pm_steel")
    s.prices["tools"]["buy"] = None
    assert not industry.consumer_viable(GD, s, buyer, "pm_steel")
    assert industry.consumer_viable(GD, s, buyer, "pm_pig_iron")
    buyer.current_pms = ("pm_steel",)
    assert industry.consumer_viable(GD, s, buyer, "pm_steel")
