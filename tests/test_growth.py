"""Funding regressions from the plateau in the 1.15.3 ten-year campaign."""
from dataclasses import replace

import pytest

from agent import gamedata
from agent.game import Date
from agent.strategy import construction, growth
from agent.strategy.allocation import Ledger, coordinate
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from pipeline_support import world
from test_qing import forecast, candidate, SECTOR, IRON
from test_strategy import _row

GD = gamedata.get()


def plateau(**changes):
    # qing-v3, 1845.1.1. The three province paths and five queue entries are
    # synthetic. The national balance sheet and material orders are observed.
    state = dict(money=21437904.91, balance=7907.95, income=339874.95, expenses=331966.99,
                 construction=137.99, construction_used=137.99, government_construction_used=103.49,
                 private_construction_used=34.49, construction_goods=119448.93,
                 government_construction_goods=89586.7, investment_pool=25691612.29,
                 investment_pool_change=61238.94, investment_income=29862.23,
                 private_allocation=.25, queue_private=8, queue_government=5, authority=232.5, sol=6.93,
                 radicals=19510635, population=387479001, bureaucracy=32.3, innovation=69.08,
                 innovation_cap=96.26, legitimacy=100, army_size=535)
    s = forecast(**dict(state, **changes))
    s.date = Date(1845, 1, 1)
    s.prices = {g: dict(price=p, base=base, buy=buy, sell=sell) for g,p,base,buy,sell in (
        ("wood", 24.48, 20, 14196.5, 10928.6), ("fabric", 10.04, 20, 4826.5, 8030.8),
        ("iron", 45.81, 40, 756.3, 633.5), ("tools", 51.21, 40, 1096.3, 798.1))}
    for st in s.states:
        for key in (construction.LOGGING, construction.MINE, construction.TOOLS):
            st.buildings[key] = _row(key, 3)
    s.government_queue = [dict(state_id=i%3+1, building=construction.MINE, under_construction=True,
                               points=25, weeks_left=14) for i in range(5)]
    return s


def evaluate(s):
    w = world(s, researched={"urban_planning", "shaft_mining", "steelworking"}, wars=[{"name": "war"}])
    f = derive(GD, w)
    projects = (intent(GD, w, d, "build", d.score)
                for d in construction.candidates(GD, w, w.researched, w.costs, f))
    return w, f, coordinate(GD, w, f, projects)


def test_ten_year_plateau_reserves_short_sectors_even_with_full_current_queue():
    w, facts, plan = evaluate(plateau())
    jobs = [i.args["building"] for i in plan.approved]
    assert facts.funding.target > 190 and 30000 < facts.funding.draw < 35000
    assert 1 <= jobs.count(SECTOR) <= facts.queue_buffer
    assert plan.ledger["construction"]["pending_capacity"] == 2 * len(jobs)
    assert plan.ledger["projected_runway"] is None or plan.ledger["projected_runway"] >= 52
    assert facts.government_capacity <= w.country["construction"] * .751


def test_no_speculative_private_revenue_or_reclaim_if_pool_cannot_spend():
    active = evaluate(plateau())[1].funding
    for changes in (dict(queue_private=0), dict(investment_pool=0), dict(private_construction_used=0),
                    dict(private_allocation=0), dict(investment_pool_change=-80000)):
        _, f, _ = evaluate(plateau(**changes))
        assert f.funding.private_points == 0
        assert f.funding.public_flow == pytest.approx(active.public_flow)
        assert f.funding.target < active.target


def test_public_order_throttle_needs_cash_backed_private_projects():
    changes = dict(construction=250, construction_used=250, private_construction_used=62.5,
                   government_construction_used=187.5, government_construction_goods=168750,
                   construction_goods=225000, investment_income=56250, balance=-62000)
    _, f, _ = evaluate(plateau(**changes))
    assert f.funding.planned_public < 187.5
    assert f.funding.planned_public + f.funding.private_points >= 250
    assert f.funding.public_flow == 106750
    _, f, _ = evaluate(plateau(queue_private=0, **changes))
    assert f.funding.planned_public == 187.5


@pytest.mark.parametrize("changes", [
    dict(money=4_000_000), dict(construction_used=90), dict(balance=-500_000),
])
def test_growth_pauses_on_low_reserves_idle_capacity_or_emergency(changes):
    _, f, p = evaluate(plateau(**changes))
    assert f.funding is None or f.funding.gap == 0
    assert not any(i.args["building"] == SECTOR for i in p.approved)


def test_large_investment_fund_cannot_bypass_real_material_limits():
    s = plateau(investment_pool=900_000_000)
    s.prices["wood"]["buy"] = 1.55 * s.prices["wood"]["sell"]
    _, f, plan = evaluate(s)
    assert f.funding.gap > 0
    assert not any(i.args["building"] == SECTOR for i in plan.approved)


def test_in_flight_capacity_and_frame_conversions_share_the_growth_ceiling():
    s = plateau(queue_government=0)
    s.government_queue = []
    s.states[2].buildings[SECTOR].queued = 1
    w, f, _ = evaluate(s)
    f = replace(f, funding=replace(f.funding, target=f.funding.current + 4))
    ledger = Ledger(GD, w, f)
    assert ledger.pending_capacity == 2
    assert ledger.admit(replace(candidate(1), expires=str(w.date))) is None
    assert ledger.admit(replace(candidate(2), expires=str(w.date)))[0] == "funding"
    assert growth.capacity_gain(GD, w.states[2].buildings[SECTOR], IRON) == 6


def test_finance_smooths_one_off_revenue_and_ignores_incomplete_observations():
    w, f, _ = evaluate(plateau())
    spike = world(plateau(balance=160000))
    smooth = derive(GD, spike, {"construction_funding": f.funding.history()})
    assert smooth.funding.public_flow < derive(GD, spike).funding.public_flow
    assert derive(GD, world(plateau(investment_pool=None))).funding is None


@pytest.mark.parametrize("changes,public,private", [
    # qing-v4, 1838.11.1 and 1839.1.1. The queue and the cash accounts
    # disagree in opposite directions around a project completion.
    (dict(balance=19442.88, construction=129.72, construction_used=129.72,
          government_construction_used=67.23, private_construction_used=62.49,
          construction_goods=137330.05, government_construction_goods=71174.04,
          investment_pool_change=48653.27, investment_income=34332.51), 122440.42, 82985.78),
    (dict(balance=73526.92, construction=129.76, construction_used=129.76,
          government_construction_used=97.32, private_construction_used=32.44,
          construction_goods=83226.66, government_construction_goods=62419.99,
          investment_pool_change=49844.57, investment_income=33993.93), 122759.65, 83838.50),
])
def test_one_private_transfer_is_reconciled_across_both_accounts(changes, public, private):
    w, f, _ = evaluate(plateau(**changes))
    assert f.funding.public_flow == pytest.approx(public)
    assert f.funding.private_flow == pytest.approx(private)
    assert public + private == pytest.approx(
        changes["balance"] + changes["construction_goods"] + changes["investment_pool_change"])
    ledger = Ledger(GD, w, f)
    assert ledger.billed == pytest.approx(public - changes["balance"])
    assert ledger.material(ledger.public_bills) == pytest.approx(
        max(0, f.government_capacity * f.unit_cost - ledger.billed))


def test_private_ramp_uses_paid_work_and_cannot_force_an_unfunded_public_share():
    s = plateau(private_allocation=.75, private_construction_used=1, government_construction_used=136.99,
                government_construction_goods=118580, investment_income=869)
    f = evaluate(s)[1].funding
    assert f.private_points < f.current * .4
    # Large pool, strong private orders, insufficient public cash flow.
    s = plateau(balance=-98_000, private_construction_used=80, government_construction_used=57.99,
                government_construction_goods=50200, investment_income=69248.93)
    _, f, p = evaluate(s)
    assert f.funding.private_points > 0
    assert f.funding.target * .4 <= f.funding.public_points + .01
    assert not any(i.args["building"] == SECTOR for i in p.approved)
    # Last month's private flow must not hide a sudden funding stop.
    s.country["investment_pool_change"] = -80_000
    now = derive(GD, world(s), {"construction_funding": f.funding.history()})
    assert now.funding.private_points == 0


def test_hiring_capacity_reserves_inputs_once_and_releases_stalled_states():
    s = plateau(queue_government=0)
    s.government_queue = []
    row = s.states[0].buildings[SECTOR]
    row.levels, row.employment, row.queued = 10, .5, 1
    w, f, _ = evaluate(s)
    f = replace(f, funding=replace(f.funding, target=f.funding.current + 12))
    ledger = Ledger(GD, w, f)
    assert ledger.hiring_capacity == 10 and ledger.pending_capacity == 12
    assert ledger.demand["wood"] == 6 * 75
    assert ledger.admit(replace(candidate(2), expires=str(w.date)))[0] == "funding"
    previous = {"construction_funding": f.funding.history()}
    stalled = derive(GD, w, previous)
    assert Ledger(GD, w, stalled).pending_capacity == 2
    row.employment = .7
    active = world(s)
    assert Ledger(GD, active, derive(GD, active, previous)).hiring_capacity == pytest.approx(6)
    s.states[0].isolated = True
    assert not derive(GD, world(s), previous).funding.hiring
    s.states[0].isolated, s.states[0].unemployed = False, 0
    assert not derive(GD, world(s), previous).funding.hiring


def test_qing_v4_can_expand_despite_a_small_current_deficit():
    # Observed national balance and input market, 1850.1.1. Province mix
    # and remaining work are synthetic like the 1845 plateau above.
    s = plateau(money=13743471.71, balance=-15065.90, income=350029.04, expenses=365094.94,
                construction=135, construction_used=135, government_construction_used=101.25,
                private_construction_used=33.75, construction_goods=135846.72,
                government_construction_goods=101885.04, investment_pool=40595666.9,
                investment_pool_change=101740.68, investment_income=33961.68)
    s.prices["wood"].update(price=23.9, buy=15200.1, sell=12058.2)
    s.prices["fabric"].update(price=14.57, buy=5851.1, sell=7966)
    w = world(s, researched={"urban_planning", "shaft_mining", "steelworking"}, wars=[])
    f = derive(GD, w)
    projects = (intent(GD, w, d, "build", d.score)
                for d in construction.candidates(GD, w, w.researched, w.costs, f))
    plan = coordinate(GD, w, f, projects)
    assert f.funding.target > 170
    assert any(i.args["building"] == SECTOR for i in plan.approved)
    assert plan.ledger["projected_runway"] > 52


def test_existing_queue_with_zero_usage_is_not_a_new_game():
    s = plateau(construction_used=0, government_construction_used=0, private_construction_used=0,
                construction_goods=0, government_construction_goods=0, investment_income=0)
    _, f, plan = evaluate(s)
    assert f.funding.gap == 0
    assert not any(i.args["building"] == SECTOR for i in plan.approved)


def test_cooling_private_investment_cannot_drain_the_cash_buffer():
    # Public projects used less than the legal allocation while the
    # investment pool was flush. Keep them under budget as the pool dries up.
    s = plateau(construction=270, construction_used=205, government_construction_used=75,
                private_construction_used=130, construction_goods=205000,
                government_construction_goods=75000, investment_income=130000,
                money=7_500_000, balance=12000, investment_pool=0, investment_pool_change=0)
    w = world(s, wars=[])
    f = derive(GD, w)
    report = Ledger(GD, w, f).report()["construction"]
    assert f.funding.private_points == report["reserved_private"] == 0
    assert report["held_for_reserve"] > 0
    assert f.government_capacity == f.funding.public_points < report["legal_capacity"]
    # Cash and revenues recover, ordinary underutilization can be reclaimed.
    s.country.update(money=24_000_000, balance=150_000)
    assert derive(GD, world(s, wars=[])).government_capacity == report["legal_capacity"]


def test_upgrades_charge_the_difference_on_queued_sectors_too():
    from agent.strategy.config import Decision
    s = plateau(queue_government=1)
    s.states[0].buildings[SECTOR].queued = 1
    s.government_queue = [dict(state_id=1, building=SECTOR, under_construction=True,
                               points=25, weeks_left=1)]
    w, f, _ = evaluate(s)
    ledger = Ledger(GD, w, f)
    # Wood and fabric for the actual frame plus 1000 workers at the
    # fixture wage. Unlocking iron does not by itself switch this state.
    wooden_cost = 75 * 24.48 + 25 * 10.04 + 15
    assert ledger.upkeep == pytest.approx(wooden_cost)
    decision = Decision("set_pm", dict(state=1, building=SECTOR, pm=IRON))
    upgrade = intent(GD, w, decision, "生产", 280)
    assert ledger.admit(upgrade) is None
    iron_cost = 40 * 24.48 + 20 * 10.04 + 50 * 45.81 + 10 * 51.21 + 15
    assert ledger.spent.weekly == pytest.approx(2 * (iron_cost - wooden_cost))
    assert ledger.pending_capacity == 2 + 2 * (5 - 2)


def test_private_slot_reservation_uses_game_limit_for_actual_charges():
    s = plateau(queue_government=5, construction=250, construction_used=250,
                government_construction_used=187.5, private_construction_used=62.5,
                government_construction_goods=168750, construction_goods=225000,
                investment_income=56250, balance=-62000)
    w, f, _ = evaluate(s)
    f = replace(f, government_capacity=143)
    ledger = Ledger(GD, w, f)
    assert ledger.lending and ledger.legal_capacity == 187.5
    job = replace(candidate(1, points=400, building=construction.MINE), expires=str(w.date))
    assert ledger.admit(job) is None
    assert max(ledger.report()["construction"]["government_by_week"]) == 150
    second = replace(job, key="second")
    assert ledger.admit(second)[0] == "private_slots"
    assert len(ledger.work) == 6


def test_frame_supply_forecast_uses_next_batch_and_subtracts_queued_output():
    from agent.strategy import materials
    s = plateau()
    for st in s.states:
        st.buildings[SECTOR].levels = 2
    s.prices["iron"].update(buy=374.9, sell=339.1)
    s.prices["tools"].update(buy=666.1, sell=552.6)
    def gaps():
        return materials.frame_bottlenecks(GD, world(s), {"urban_planning"}, set())
    assert gaps() == {"iron": pytest.approx(60.9)}
    s.states[0].buildings[construction.MINE].queued = 2
    assert gaps()["iron"] == pytest.approx(28.9)
    s.states[0].buildings[construction.MINE].queued = 4
    assert not gaps()
    s.states[0].buildings[construction.MINE].queued = 0
    assert not materials.frame_bottlenecks(GD, world(s), set(), set())


def test_dormant_industry_has_a_budgeted_exit_and_cooldown():
    from agent.memory import Memory
    from agent.actions import ActionResult
    from agent.strategy import subsidies
    s = plateau(queue_government=0)
    s.government_queue = []
    s.prices["coal"] = dict(price=32, sell=740, buy=790, base=30)
    s.prices["steel"] = dict(price=12.5, sell=.5, buy=0, base=50)
    key = "building_steel_mill"
    row = s.states[0].buildings[key] = _row(key, 1, employment=.008)
    row.can_subsidize = True
    mem = Memory()
    def decisions():
        w = world(s, researched={"mechanical_tools", "steelworking"})
        facts = derive(GD, w)
        return w, facts, list(subsidies.startup(GD, w, facts, mem))
    w, f, batch = decisions()
    assert len(batch) == 1 and batch[0].args["startup"] == "steel"
    launch = intent(GD, w, batch[0], "补贴", 90)
    assert 3000 < launch.cost.weekly < 5000 and not Ledger(GD, w, f).admit(launch)
    mem.remember(launch, ActionResult(True, "start"), f.month)
    row.subsidized = True
    s.date = Date(1845, 6, 1)
    assert not decisions()[-1]
    s.date = Date(1845, 7, 1)
    w, f, batch = decisions()
    assert not batch[0].args["on"]
    mem.remember(intent(GD, w, batch[0], "补贴", 1), ActionResult(True, "stop"), f.month)
    assert not mem.startup_subsidies and mem.blocked[launch.key] == f.month + 12
    row.subsidized = False
    s.prices["coal"]["sell"] = 0
    assert not decisions()[-1]


def test_limited_growth_tax_respects_welfare_and_timing():
    from agent.strategy import budget
    s = plateau(construction=300, construction_used=300, government_construction_used=180,
                private_construction_used=120, government_construction_goods=160000,
                construction_goods=260000, investment_income=100000, investment_pool_change=10000,
                balance=-60000, sol=8.2, radicals=10_000_000)
    s.tax_level="Low"
    s.prices["grain"] = dict(price=18, base=20, buy=12000, sell=14500)
    w = world(s, wars=[])
    f = derive(GD, w)
    assert budget.decide(w, f).args["level"] == "Medium"
    assert not budget.decide(w, f, f.month - 2)
    s.country["sol"] = 7.4
    assert not budget.decide(world(s), f)
    s.country["sol"] = 8.5
    s.prices["grain"]["price"] = 25
    assert not budget.decide(world(s), f)
    s.tax_level = "Medium"
    assert budget.decide(world(s), f, f.month - 1).args["level"] == "Low"


@pytest.mark.parametrize("first", ["build", "set_pm"])
def test_new_industrial_levels_require_repricing_before_whole_state_pm(first):
    from agent.strategy.config import Decision
    s = plateau(queue_government=0)
    s.government_queue = []
    s.prices["coal"] = dict(price=30, sell=600, buy=450, base=30)
    key = "building_sulfur_mine"
    for st in s.states:
        st.buildings[key] = _row(key, 1)
        st.buildings[key].current_pms = ("pm_picks_and_shovels_building_sulfur_mine",)
    w = world(s, researched={"atmospheric_engine","shaft_mining"})
    def action(kind, sid):
        args = dict(state=sid, building=key)
        if kind == "set_pm":
            args["pm"] = "pm_atmospheric_engine_pump_building_sulfur_mine"
        return intent(GD, w, Decision(kind,args), "生产", 100 if kind == first else 80)
    other = "build" if first == "set_pm" else "set_pm"
    ledger = Ledger(GD, w, derive(GD, w))
    assert ledger.admit(action(first, 1)) is None
    assert ledger.admit(action(other, 1))[0] == "conflict"
    assert ledger.admit(action(other, 2)) is None
