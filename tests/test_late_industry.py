"""Late Qing industrial choices using the recorded December 1935 market."""
from dataclasses import replace

import pytest

from agent.strategy import allocation, industry, living_standards, materials, production, research
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from pipeline_support import world
from test_private_growth import GD, IRON, SECTOR, before, market
from test_strategy import _row

STEEL = "pm_steel_frame_buildings"
MINE = "building_iron_mine"
FACTORY = "building_explosives_factory"
TECHS = {"steel_frame_buildings", "urban_planning", "shaft_mining", "intensive_agriculture",
         "nitroglycerin", "dynamite", "steelworking", "bessemer_process", "reinforced_concrete",
         "rotary_valve_engine"}


def scene(levels=6):
    # Synthetic state paths preserve national installed capacity and the
    # observed order of magnitude of the smallest iron mine and idle plants.
    s = market()
    s.states[0].buildings[SECTOR].levels = levels
    s.states[1].buildings[SECTOR].levels = 220 - levels
    mine = s.states[0].buildings[MINE] = _row(MINE, 3, wage=500)
    mine.current_pms = ("pm_picks_and_shovels_building_iron_mine", "pm_no_explosives")
    plant = s.states[1].buildings[FACTORY] = _row(FACTORY, 3, employment=.5)
    plant.current_pms = ("pm_vacuum_evaporation",)
    return s


def report(s):
    w = world(s, researched=TECHS, wars=[])
    previous = dict(date="1935.11.1", goods=s.prices, construction_funding=before().history())
    return w, derive(GD, w, previous)


def mine_changes(s):
    w, f = report(s)
    return [d for d in production.candidates(GD, w, TECHS, facts=f) if d.args["building"] == MINE]


def test_six_level_conversion_waits_for_actual_supply_and_uses_a_viable_small_customer():
    s = scene()
    w, f = report(s)
    rate = f.funding.capacity_multiplier
    assert rate == pytest.approx(1.15)
    gaps = materials.frame_bottlenecks(GD, w, TECHS, set(), multiplier=rate)
    assert gaps == {"explosives": pytest.approx(103.)}  # 60 × 1.15 / .25 − 173
    assert not production.construction_pm_candidates(GD, w, TECHS, facts=f)
    assert not industry.forecast(GD, w, TECHS, set(), f).ready[FACTORY]
    mine, = mine_changes(s)
    assert mine.args["pm"] == "pm_dynamite_building_iron_mine"
    ledger = allocation.Ledger(GD, w, f)
    assert not ledger.admit(intent(GD, w, mine, "生产", 35))
    assert ledger.demand["explosives"] == 30  # no construction multiplier on a mine
    # No future output is credited. A fresh observation can authorize it.
    s.prices["explosives"].update(sell=290, buy=220, price=38.)
    w, f = report(s)
    frame, = production.construction_pm_candidates(GD, w, TECHS, facts=f)
    assert frame.args["pm"] == STEEL
    assert not mine_changes(s)


def test_two_levels_fit_and_all_inputs_are_charged_at_the_measured_rate():
    w, f = report(scene(2))
    frame, = production.construction_pm_candidates(GD, w, TECHS, facts=f)
    assert 280 < frame.score <= 330 and "单位用料" in frame.why
    ledger = allocation.Ledger(GD, w, f)
    assert not ledger.admit(intent(GD, w, frame, "生产", frame.score))
    assert ledger.demand == pytest.approx(dict(explosives=23, glass=92, steel=115, tools=23))
    assert ledger.pending_capacity == pytest.approx(11.5)
    assert not production.construction_pm_candidates(
        GD, w, TECHS, facts=f, blocked={f"pm:1:{SECTOR}": f.month + 1})


@pytest.mark.parametrize("reason", ["missing", "ambiguous", "cost", "jobs", "hiring", "famine", "glass", "queue"])
def test_price_alone_never_authorizes_a_steel_switch(reason):
    s = scene(2)
    state = s.states[0]
    row = state.buildings[SECTOR]
    if reason == "missing":
        row.current_pms = ()
    if reason == "ambiguous":
        row.current_pms = (IRON, "pm_wooden_buildings")
    if reason == "cost":
        for good in ("wood", "iron", "fabric", "tools"):
            s.prices[good]["price"] = 10
    if reason == "jobs":
        state.unemployed = 0
    if reason == "hiring":
        row.employment = .75
    if reason == "famine":
        state.famine = True
    if reason == "glass":
        s.prices["glass"]["sell"] = 1000
    if reason == "queue":
        row.queued = 4
    w, f = report(s)
    assert not production.construction_pm_candidates(GD, w, TECHS, facts=f)


@pytest.mark.parametrize("reason", ["unknown", "oversupply", "unprofitable", "unemployed", "no_idle", "too_big"])
def test_do_not_create_a_customer_at_any_cost(reason):
    s = scene()
    row = s.states[0].buildings[MINE]
    if reason == "unknown":
        row.current_pms = ()
    if reason == "oversupply":
        s.prices["iron"]["sell"] = 49000
    if reason == "unprofitable":
        row.wages_expense = 100000
    if reason == "unemployed":
        row.employment = .35
    if reason == "no_idle":
        s.states[1].buildings[FACTORY].employment = 1
    if reason == "too_big":
        row.queued = 30
    assert not mine_changes(s)


def test_construction_technology_competes_on_real_cost_and_usable_inputs():
    w, f = report(scene())
    tech = "pneumatic_tools"
    w = replace(w, researched=set(GD.techs) - {tech, "camera"},
                technology_costs={tech: 15000, "camera": 12500})
    assert materials.throughput_gain(GD, w, f, .10) == pytest.approx(116.)
    assert research.prioritize(GD, w, f)[0].args["tech"] == tech
    costly = replace(w, technology_costs={tech: 40000, "camera": 12500})
    assert research.prioritize(GD, costly, f)[0].args["tech"] == "camera"
    blocked = replace(w, prices={**w.prices, "iron": dict(price=65., buy=30000, sell=21000)})
    assert research.prioritize(GD, blocked, f)[0].args["tech"] == "camera"
    assert research.prioritize(
        GD, w, replace(f, funding=replace(f.funding, utilization=.75)))[0].args["tech"] == "camera"


def test_soft_unity_warning_defers_the_prerequisite_but_never_empties_the_slot():
    s = scene()
    s.country.update(population=500_000_000, radicals=90_000_000, fragile_unity=3)
    done = set(GD.techs) - {"pan-nationalism", "corporatism", "telephone"}
    w = world(s, researched=done, wars=[])
    items = research.prioritize(GD, w, derive(GD, w))
    assert [item.args["tech"] for item in items] == ["telephone", "pan-nationalism"]
    w = replace(w, researched=done | {"telephone"})
    assert research.prioritize(GD, w, derive(GD, w))[0].args["tech"] == "pan-nationalism"


def test_food_method_cannot_expand_a_shortage_or_spend_unconfirmed_grain():
    s = scene()
    row = s.states[0].buildings["building_food_industry"] = _row("building_food_industry", 10)
    row.current_pms = ("pm_bakery",)
    s.prices["grain"] = dict(buy=55768, sell=44098, base=20, price=23.96)
    w, f = report(s)
    assert living_standards.protects_staples(GD, w, f, row, "pm_baking_powder")
    s.prices["grain"].update(sell=59000, price=19)
    w, f = report(s)
    assert not living_standards.protects_staples(GD, w, f, row, "pm_baking_powder")
    assert living_standards.protects_staples(GD, w, replace(f, grain_at_risk=1000), row, "pm_baking_powder")
