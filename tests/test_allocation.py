"""Construction consumes one shared budget, including outstanding commitments."""
from copy import deepcopy
import json

import pytest

from agent import gamedata, observe, runner
from agent.actions import ActionResult
from agent.observe import StateRow
from agent.strategy import allocation, budget, construction, plan
from agent.strategy.config import Decision
from agent.strategy.allocation import Candidate, Cost, coordinate, Ledger
from agent.strategy.facts import derive
from pipeline_support import prepare, world as freeze
from test_strategy import _row, _snap


KEY = "building_textile_mill"


def world(**changes):
    country = dict(balance=60_000, money=40_000_000, expenses=90_000,
                   construction=100, construction_used=100, construction_goods=100_000,
                   government_construction_used=0, government_construction_goods=0)
    country.update(changes)
    snap = _snap(**country)
    state = StateRow(0, 1, "one", 100, 20, 100, 10_000_000, None, unemployed=100000)
    state.buildings = {KEY: _row(KEY, 10), construction.ADMIN: _row(construction.ADMIN, 5)}
    snap.states = [state]
    snap.government_queue = []
    return snap


def item(key, cost=Cost(), **kw):
    return Candidate(key, "test", Decision("investment"), 1, "1836.1.1", cost, **kw)


def allocate(snap, *items, blocked=None):
    gd, w = gamedata.get(), freeze(snap)
    return coordinate(gd, w, derive(gd, w), items, blocked)


@pytest.mark.parametrize("field,units,code", [
    ("authority", 100, "authority"), ("bureaucracy", 100, "bureaucracy"),
    ("cash", 600000, "runway"), ("weekly", 20000, "runway")])
def test_cumulative_budget_and_affordable_backup(field, units, code):
    snap = world(money=1_800_000, balance=10000, authority=150, bureaucracy=650)
    cost = Cost(**{field:units})
    cheaper = Cost(**{field:units/4})
    result = allocate(snap, item("a",cost), item("b",cost), item("c",cheaper))
    assert [i.key for i in result.approved] == ["a","c"]
    assert [r.code for r in result.rejected] == [code]
    assert result.ledger["totals"][field] == units * 1.25


@pytest.mark.parametrize("field", ["cash","weekly","authority","bureaucracy","points"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), None, -1])
def test_invalid_resource_cost_cannot_be_free(field, value):
    result = allocate(world(), item("a", Cost(**{field:value})))
    assert result.rejected[0].code == "unknown_cost"


def test_dependencies_conflicts_cycles_expiry_and_cooldown():
    snap = world()
    expired = item("expired")
    from dataclasses import replace
    result = allocate(snap, item("b",requires=("a",)),item("a",conflicts=("x",)),
                      item("c",conflicts=("x",)),item("d",requires=("c",)),
                      item("e",requires=("f",)),item("f",requires=("e",)),
                      replace(expired, expires="1835.1.1"), item("cool"), blocked={"cool":99999})
    assert [i.key for i in result.approved] == ["a","b"]
    assert {r.candidate.key:r.code for r in result.rejected} == {
        "c":"conflict", "d":"dependency","e":"dependency","f":"dependency",
        "expired":"expired","cool":"cooldown"}
    assert len(result.to_dict()["rejected"]) == 6


def test_waiting_projects_never_multiply_weekly_materials():
    s = world(construction=25, construction_used=25, construction_goods=25000,
              government_construction_goods=25000, government_construction_used=25)
    s.government_queue = [dict(state_id=1, building=KEY, under_construction=(i==0)) for i in range(20)]
    result = allocate(s, item("a", Cost(points=25)))
    assert result.rejected[0].code == "queue"
    report = result.ledger["construction"]
    assert report["government_by_week"] == [25]*5
    assert report["incremental_material"] == 1250
    s.government_queue.append(dict(state_id=1, building=construction.ADMIN, under_construction=False))
    assert allocate(s).ledger["construction"]["queued_upkeep"] > 0


def test_surplus_backs_expansion_iron_and_innovation_beyond_active_window():
    s = world(construction=25, construction_used=25, construction_goods=25000,
              government_construction_goods=25000, government_construction_used=25,
              balance=100000, innovation=50, innovation_cap=75)
    s.tax_level = "Low"
    s.prices = {"iron": dict(price=48, base=40, buy=200, sell=160)}
    sector, uni, mine = construction.SECTOR, construction.UNIVERSITY, "building_iron_mine"
    s.states[0].buildings = {sector: _row(sector, 6), uni: _row(uni), mine: _row(mine)}
    s.states[0].buildings[sector].current_pms = ("pm_wooden_buildings",)
    p = prepare(s, researched={"urban_planning", "academia", "shaft_mining"})
    jobs = [i.args["building"] for i in p.approved if i.kind == "build"]
    assert jobs.count(sector) >= 2 and uni in jobs and mine in jobs
    assert any(i.kind == "set_pm" and i.args["pm"] == "pm_iron_frame_buildings" for i in p.approved)
    report = p.ledger["construction"]
    assert 0 < report["waiting_after_window"] <= report["wait_limit"]
    assert report["incremental_material"] == 1250 and p.ledger["projected_balance"] > 0
    s.country["balance"] = 1000
    p = prepare(s, researched={"urban_planning"})
    assert not any(i.kind == "set_pm" or i.args.get("building") == sector for i in p.approved)
    assert p.ledger["construction"]["wait_limit"] == 0


@pytest.mark.parametrize("change", [
    dict(state_id=100),dict(state_id=None),dict(under_construction=None),
    dict(building="building_barrack"),dict(building="unmapped")])
def test_unknown_queue_cost_or_identity_blocks_both_build_and_subsidy(change):
    s = world()
    s.government_queue = [{**dict(state_id=1, building=KEY, under_construction=False), **change}]
    result = allocate(s, item("build",Cost(points=25)), item("subsidy", Cost(weekly=100)))
    assert [r.code for r in result.rejected] == ["observation"]*2


@pytest.mark.parametrize("change", [dict(queue_government=1),dict(construction_goods=None),
    dict(construction_used=float("nan")),dict(government_construction_goods=-1)])
def test_missing_observation_closes_new_spending_only(change):
    s = world(**change)
    result = allocate(s, item("economic",Cost(weekly=500)),item("free"))
    assert [r.code for r in result.rejected] == ["observation"]
    assert [i.key for i in result.approved] == ["free"]


def test_private_mixed_levels_are_not_a_government_bill():
    s = world()
    s.states[0].buildings[construction.ADMIN].queued = 100
    assert allocate(s).ledger["construction"]["queued_upkeep"] == 0


def test_investment_income_is_not_spent_twice():
    s = world(investment_income=1000000, money=1500000, balance=1)
    assert allocate(s,item("a",Cost(weekly=50000))).rejected[0].code == "runway"


def test_queue_observation_preserves_stable_identity_and_unknown_values():
    class Bridge:
        def rows(self, source, fields):
            assert source == observe.GOV_QUEUE and fields[-1].endswith('GetState.GetID')
            return [[KEY, 'one', '4', '1', '25', '42'], [KEY, 'two', '4', 'bad', '\x01error', '\x01error']]
    rows = observe.construction_queue(Bridge())
    assert rows[0]['state_id'] == 42 and rows[0]['points'] == 25
    assert rows[1]['state_id'] is None and rows[1]['under_construction'] is None and rows[1]['points'] is None


@pytest.mark.parametrize('text', ['nan', 'inf', '-inf'])
def test_nonfinite_observation_is_unknown(text):
    assert observe._f(text) is None
