"""The 1.15.3 endgame: private use can sustainably exceed its legal share."""
import json

import pytest

from agent.game import Date
from agent.strategy.config import profile
from agent.strategy.facts import derive, government_capacity
from pipeline_support import world
from test_growth import GD, plateau
from test_qing import IRON, SECTOR, forecast


# Real monthly observations from qing-peace/review-1936/active-fiscal.
# Treasury, balance, income, expenses, capacity, government/private use,
# gross/public materials, reimbursement, investment pool and net change.
LATE = [
    (39418750.77, -21153.81, 1795665.56, 1816819.38, 1342.52, 100.94, 1241.57,
     1001813.17, 75326.33, 926476.82, 1134988101.51, 1045422.50),
    (39439510.97, -16487.34, 1801722.06, 1818209.41, 1343.68, 100.94, 1242.74,
     1006757.40, 75627.61, 931089.51, 1139067415.56, 1043984.59),
    (39446143.39, 22012.66, 1851728.30, 1829715.63, 1344., 33.65, 1310.34,
     1009854.02, 25276.64, 984567.28, 1144112382.55, 968058.15),
]


def market(index=2, **changes):
    money, balance, income, expenses, total, gov, private, goods, public, paid, pool, net = LATE[index]
    active = 1 if index == 2 else 3
    c = dict(money=money, balance=balance, income=income, expenses=expenses,
             construction=total, construction_used=total, government_construction_used=gov,
             private_construction_used=private, construction_goods=goods,
             government_construction_goods=public, investment_income=paid,
             investment_pool=pool, investment_pool_change=net, private_allocation=.75,
             queue_private=68, queue_government=active)
    s = forecast(**dict(c, **changes))
    s.date = Date(1935, 10 + index, 1)
    # Collapse the observed 220 iron and six steel levels into three
    # synthetic state paths. Use the measured public per-project rate.
    for st, levels, method in zip(s.states, (110, 110, 6), (IRON, IRON, "pm_steel_frame_buildings")):
        row = st.buildings[SECTOR]
        row.levels, row.current_pms = levels, (method,)
    s.government_queue = [dict(state_id=i+1, building="building_iron_mine", under_construction=True,
                               points=gov / active, weeks_left=8) for i in range(active)]
    s.prices = {g: dict(price=p, base=GD.goods[g]["cost"], buy=buy, sell=sell)
                for g, p, buy, sell in (
                    ("wood", 24.54, 61382, 47111), ("tools", 29.90, 31594, 42229),
                    ("fabric", 15.76, 35258, 45207), ("iron", 41.97, 31838, 29872),
                    ("steel", 49.07, 20939, 21455), ("explosives", 30.32, 113, 173),
                    ("glass", 40.36, 3336, 3296))}
    return s


def scan(s, prior=None, **extra):
    w = world(s, **dict(dict(wars=[]), **extra))
    state = {"construction_funding": json.loads(json.dumps(prior.history()))} if prior else {}
    return derive(GD, w, state).funding


def before():
    return scan(market(1), scan(market(0)))


def test_paid_private_work_changes_the_target_without_crediting_the_treasury():
    s = market()
    prior = before()
    assert prior.private_expansion_points == prior.short_public_cash == 0
    f = scan(s, prior)
    assert f.capacity_multiplier == pytest.approx(1.15)
    assert f.target > 1400 and f.private_expansion_points == pytest.approx(f.gap)
    assert f.public_points / .25 < f.current  # the old reverse calculation locked further growth
    assert f.planned_public < f.short_public_points <= government_capacity(s.country)
    assert f.short_public_cash >= f.unit * 25
    assert f.short_public_cash + f.draw * 52 + f.gap * f.unit * 16 <= f.free_cash
    # A larger pool is neither ordinary government revenue nor extra runway.
    wealthier = scan(market(investment_pool=3e9), prior)
    assert (wealthier.public_flow, wealthier.short_public_cash, wealthier.planned_public) == (
        f.public_flow, f.short_public_cash, f.planned_public)
    assert len(f.history()["private_history"]) == 3


def test_short_job_during_zero_ordinary_quota_needs_real_cash_and_slots():
    prior = None
    detailed = None
    jobs = [dict(under_construction=i < 40, points=33.60 if i < 40 else 0.,
                 building="building_iron_mine", state_id=1, weeks_left=8) for i in range(68)]
    for i in range(3):
        # A 1921-style full private queue: 68 slots at the conservative
        # 25-point rate leave only 16 points past the installed 1,344.
        s = market(i, construction=1344, construction_used=1344, private_construction_used=1344,
                   government_construction_used=0, government_construction_goods=0, queue_government=0,
                   construction_goods=950000, investment_income=950000, money=28_000_000,
                   income=1665000, expenses=1655000, balance=10000)
        s.government_queue = []
        prior = scan(s, prior)
        detailed = scan(s, detailed, private_queue=jobs)
    assert prior.planned_public == 0
    assert prior.private_expansion_points == pytest.approx(16)
    assert prior.short_public_points == 25
    assert prior.short_public_cash >= 25 * prior.unit
    assert prior.short_public_cash < 2 * 25 * prior.unit
    # A reconciled, busy private queue supplies a better speed estimate.
    # At that higher speed the binding constraint becomes the treasury
    # reserve for the extra gross purchases, not the number of slots.
    reserve_room = (detailed.free_cash - 52 * detailed.draw - detailed.short_public_cash) / (16 * detailed.unit)
    assert detailed.private_expansion_points == pytest.approx(reserve_room)
    assert detailed.private_expansion_points > prior.private_expansion_points
    assert detailed.paid_private_points <= 1344
    assert detailed.short_public_cash == pytest.approx(prior.short_public_cash)


@pytest.mark.parametrize("fault", ["empty", "truncated", "unknown", "mismatch", "no_backlog"])
def test_private_queue_inconsistencies_never_authorize_extra_capacity(fault):
    s = market()
    private = s.country["private_construction_used"]
    active = 68 if fault == "no_backlog" else 40
    jobs = [dict(under_construction=i < active, points=private / active if i < active else 0.,
                 state_id=1, building="building_paper_mill", weeks_left=8) for i in range(68)]
    if fault == "empty":
        jobs.clear()
    elif fault == "truncated":
        jobs.pop()
    elif fault == "unknown":
        jobs[0]["under_construction"] = None
    elif fault == "mismatch":
        jobs[1]["points"] += 30
    f = scan(s, before(), private_queue=jobs)
    assert f.private_expansion_points == f.short_public_cash == 0
    if fault == "empty":
        assert f.private_points == 0


@pytest.mark.parametrize("changes", [
    dict(investment_income=0), dict(investment_income=700000),
    dict(investment_pool_change=-1000), dict(investment_pool=1e9),
    dict(queue_private=0), dict(queue_private=40), dict(private_construction_used=0),
    dict(construction_paused=True), dict(construction_used=1000, private_construction_used=966.35),
    dict(money=25_000_000), dict(balance=-70000), dict(private_allocation=.50),
])
def test_reimbursement_orders_pool_drawdowns_and_public_cash_fail_closed(changes):
    f = scan(market(**changes), before())
    assert f.private_expansion_points == f.short_public_points == f.short_public_cash == 0


def test_occupancy_is_not_authority_to_spend_during_war_or_after_a_gap():
    s, prior = market(), before()
    assert not scan(s, prior, wars=[{"name": "war"}]).private_expansion_points
    assert not scan(s, prior, plays=[{"targeted": True}]).private_expansion_points
    assert not scan(s, prior, wars=None).private_expansion_points
    s.date = Date(1936, 2, 1)
    assert not scan(s, prior).private_expansion_points


def test_funding_respects_actual_frames_vacancies_and_input_supply():
    s, prior = market(), before()
    s.states[0].buildings[SECTOR].employment = .5
    assert not scan(s, prior).private_expansion_points
    s.states[0].buildings[SECTOR].employment = 1
    s.prices["explosives"]["sell"] = 20
    # 40 extra wood orders allow five points. A full level at 1.15
    # throughput needs 46 wood and produces 5.75 points.
    wood = s.prices["wood"]
    wood["sell"] = (wood["buy"] + 40) / profile(s)["industrialization"]["input_buy_sell_limit"]
    assert scan(s, prior).private_expansion_points == pytest.approx(5)
    wood["sell"] = (wood["buy"] + 46) / profile(s)["industrialization"]["input_buy_sell_limit"]
    assert scan(s, prior).private_expansion_points == pytest.approx(5.75)
    wood["sell"] = 0
    assert not scan(s, prior).private_expansion_points
    s.states[0].buildings[SECTOR].current_pms = ()
    assert scan(s, prior).capacity_multiplier == 1
    assert scan(plateau()).capacity_multiplier == 1  # incomplete synthetic national inventory


def test_credit_requires_sustained_growth_not_one_good_month_after_a_drawdown():
    f = scan(market(1, investment_pool=1.08e9), scan(market(0, investment_pool=1.15e9)))
    rebound = scan(market(2, investment_pool=1.12e9), f)
    assert not rebound.private_expansion_points
    assert not rebound.short_public_cash


def test_real_loan_or_default_never_qualifies():
    assert scan(market(credit_left=0), before()) is None
    assert scan(market(in_default=True), before()) is None
