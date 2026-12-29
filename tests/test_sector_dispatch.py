"""A temporary public construction slot cannot finance a permanent payroll."""
from dataclasses import replace

import pytest

from agent import executor
from agent.actions import ActionResult
from agent.gamedata import get
from agent.memory import Memory
from agent.strategy import allocation, construction, project_costs
from agent.strategy.allocation import Ledger, coordinate
from agent.strategy.config import Decision
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from pipeline_support import live, world
from test_private_growth import before, market, scan
from test_strategy import _row

GD = get()
SECTOR, MINE = construction.SECTOR, construction.MINE
TECHS = {"urban_planning", "steelworking", "shaft_mining", "steel_frame_buildings"}


def staffed(index=2, **changes):
    """Observed national data from the late campaign, three synthetic states."""
    s = market(index, **changes)
    for st in s.states:
        row = st.buildings[SECTOR]
        row.wages_expense, row.employed, row.wage_rate = row.levels * 70., row.levels * 1000, 520.
        st.buildings[MINE] = _row(MINE, 1)
    return s


def evaluate(s, prior=None):
    w = world(s, wars=[], researched=TECHS)
    previous = {"construction_funding": (prior or before()).history()}
    return w, derive(GD, w, previous)


def empty_queue():
    prior = None
    for i in range(3):
        s = staffed(i, construction=1344, construction_used=1344, private_construction_used=1344,
                    government_construction_used=0, government_construction_goods=0, queue_government=0,
                    construction_goods=950000, investment_income=950000, money=28_000_000,
                    income=1665000, expenses=1655000, balance=10000)
        s.government_queue = []
        if i < 2:
            prior = scan(s, prior)
    return s, *evaluate(s, prior)


def order(w, sid=1, key=SECTOR):
    return intent(GD, w, Decision("build", dict(state=sid, building=key)), "建造", 240.)


def test_zero_ordinary_capacity_funds_one_real_short_job_and_its_wages():
    _, w, f = empty_queue()
    assert f.government_capacity == 0 and f.funding.private_expansion_points == pytest.approx(16)
    jobs = construction.candidates(GD, w, w.researched, w.costs, f)
    assert jobs and all(job.args["building"] == SECTOR for job in jobs)
    projects = [order(w), order(w, 2), order(w, 3, MINE)]
    plan = coordinate(GD, w, f, projects)
    assert plan.approved == projects[:1]
    budget = plan.ledger["construction"]
    assert budget["government_by_week"] == [25, 0, 0, 0, 0]
    assert budget["pending_capacity"] == pytest.approx(5.75)
    assert budget["short_cash_used"] == 25 * f.unit_cost <= f.funding.short_public_cash
    assert budget["sector_payroll"] == plan.ledger["totals"]["weekly"] == pytest.approx(70)
    assert budget["private_material"] == pytest.approx((projects[0].cost.weekly - 70) * 1.15)
    assert budget["waiting_after_window"] == 0


def test_public_standing_cost_retains_the_unpaid_fraction_of_materials():
    w, f = evaluate(staffed())
    item = order(w)
    quote = project_costs.estimate(GD, w, item.decision, w.researched, w.costs)
    assert quote.sector_payroll == 70
    assert quote.operating_weekly == quote.sector_materials + quote.sector_payroll
    ledger = Ledger(GD, w, f)
    assert ledger.admit(item) is None
    share = min(w.country["private_construction_used"] / w.country["construction"],
                w.country["investment_income"] / w.country["construction_goods"])
    assert ledger.private_material == pytest.approx(quote.sector_materials * 1.15 * share)
    assert ledger.spent.weekly == pytest.approx(quote.sector_payroll + quote.sector_materials * 1.15 * (1 - share))
    # Without verified increment, no ordinary budget may assume any new transfer.
    ordinary = Ledger(GD, w, replace(f, funding=replace(f.funding, private_expansion_points=0)))
    assert ordinary.admit(item) is None
    assert ordinary.spent.weekly == pytest.approx(quote.sector_materials * 1.15 + quote.sector_payroll)


@pytest.mark.parametrize("change", [
    {"short_public_points": 24.9}, {"short_public_cash": 18_624}, {"short_public_cash": 0},
    {"public_flow": 69}, {"payroll_shock_weekly": 9999},
])
def test_one_shilling_too_little_and_unaffordable_payroll_do_not_leak_a_reservation(change):
    _, w, f = empty_queue()
    ledger = Ledger(GD, w, replace(f, funding=replace(f.funding, **change)))
    prior = ledger.report()
    assert ledger.admit(order(w)) is not None
    assert ledger.report() == prior and not ledger.short_jobs and not ledger.work


@pytest.mark.parametrize("changes", [
    dict(queue_private=0), dict(queue_government=1), dict(investment_pool=1), dict(investment_pool_change=-1),
    dict(investment_income=0), dict(investment_income=None), dict(credit_left=0), dict(in_default=True),
    dict(construction_paused=True), dict(conflict=True), dict(money=26_500_000),
    dict(construction_used=1000, private_construction_used=1000),
    dict(construction_goods=1_200_000, investment_income=1_200_000),
])
def test_revalidation_blocks_stale_private_support_or_live_cash(changes):
    s, w, f = empty_queue()
    s.country.update(changes)
    ledger = Ledger(GD, w, f)
    assert ledger.admit(order(w), s) is not None
    assert not ledger.work and ledger.pending_capacity == ledger.short_cash_used == 0


@pytest.mark.parametrize("change", [
    "employment", "wage", "finance", "staff", "queued", "access", "isolated", "can_queue", "prices", "frame",
])
def test_recheck_entire_site_before_spending_the_short_allowance(change):
    s, w, f = empty_queue()
    st = s.state(1)
    row = st.buildings[SECTOR]
    if change == "employment":
        row.employment = .5
    elif change == "wage":
        row.wages_expense = row.levels * 20_000
    elif change == "finance":
        row.financials_complete = False
    elif change == "staff":
        st.unemployed = 0
    elif change == "queued":
        row.queued = 1
    elif change == "access":
        st.infrastructure = st.infrastructure_usage + 1.9
    elif change == "isolated":
        st.isolated = True
    elif change == "can_queue":
        row.can_queue = False
    elif change == "prices":
        s.prices["iron"]["price"] = None
    elif change == "frame":
        row.current_pms = ("pm_wooden_buildings",)
    assert Ledger(GD, w, f).admit(order(w), s) is not None


def test_peak_includes_every_week_of_existing_work_and_does_not_pay_for_a_mine():
    w, f = evaluate(staffed())
    # An existing 33.65-point job already exceeds this 30-point plan.
    f = replace(f, government_capacity=30, funding=replace(f.funding, planned_public=30, short_public_points=63.65))
    ledger = Ledger(GD, w, f)
    assert ledger.full() and ledger.admit(order(w)) is None
    assert ledger.short_cash_used == pytest.approx((25 + 5 * 3.65) * f.unit_cost)
    saved = ledger.report()
    assert ledger.admit(order(w, 2, MINE))[0] == "private_slots"
    assert ledger.report() == saved
    too_little = replace(f, funding=replace(f.funding, short_public_cash=40 * f.unit_cost))
    assert Ledger(GD, w, too_little).admit(order(w))[0] == "private_slots"


def test_ordinary_supplier_and_short_project_can_be_admitted_in_either_order():
    w, f = evaluate(staffed())
    f = replace(f, government_capacity=64, funding=replace(f.funding, planned_public=64, short_public_points=97.65))
    budgets = []
    jobs = [order(w), order(w, 2, MINE)]
    for batch in (jobs, jobs[::-1]):
        ledger = Ledger(GD, w, f)
        for item in batch:
            assert ledger.admit(item) is None
        budgets.append(ledger.report()["construction"])
        assert ledger.admit(order(w, 3, MINE))[0] == "private_slots"
    assert budgets[0] == budgets[1]
    assert budgets[0]["short_cash_used"] == pytest.approx((25 + 5 * 3.3) * f.unit_cost)


def test_pending_levels_count_at_the_calibrated_rate_and_do_not_credit_twice():
    s = staffed()
    s.state(1).buildings[SECTOR].queued = 1
    w, f = evaluate(s)
    f = replace(f, funding=replace(f.funding, target=f.funding.current + 11.5, private_expansion_points=11.5))
    ledger = Ledger(GD, w, f)
    assert ledger.pending_capacity == pytest.approx(5.75)
    assert ledger.admit(order(w, 2)) is None
    assert ledger.pending_capacity == pytest.approx(11.5)
    assert ledger.admit(order(w, 3))[0] == "funding"
    assert ledger.demand["iron"] == pytest.approx(115)


def test_executor_commits_only_verified_short_jobs_and_does_not_reuse_the_peak(monkeypatch):
    s, w, f = empty_queue()
    live(monkeypatch, s)
    jobs = [dict(under_construction=i < 40, points=33.6 if i < 40 else 0) for i in range(68)]
    monkeypatch.setattr(executor.Coverage, "construction_queue", lambda self, private=False: jobs if private else [])
    monkeypatch.setattr(executor.Coverage, "_pms", lambda self, path: ["pm_iron_frame_buildings"])
    monkeypatch.setattr(executor.observe, "prices", lambda b: s.prices)
    sent = []

    def fake_send(_, item, live_snapshot, ledger):
        sent.append((item.args["state"], ledger.short_cash_used))
        return ActionResult(len(sent) == 2, item.key)

    monkeypatch.setattr(executor, "send", fake_send)
    batch = allocation.ExecutionPlan(approved=[order(w, 1), order(w, 2), order(w, 3)], facts=f)
    results = executor.execute(None, batch, w, Memory(), lambda _: None)
    assert [r.status.value for r in results] == ["rejected", "applied", "blocked"]
    assert sent == [(1, 25 * f.unit_cost), (2, 25 * f.unit_cost)]
