"""Cash and construction when a thin investment pool borrows idle points."""
import json

import pytest

from agent.game import Date
from agent.strategy.facts import derive, government_capacity
from pipeline_support import world
from test_growth import GD, plateau


# qing-peace. Month, treasury, income, expenses, balance, occupied points,
# public, private, gross materials, public materials, reimbursement, pool,
# net change, private queue. The installed capacity was 234 throughout.
OBSERVATIONS = [
    (4, 10049611.52, 467048.47, 456095.16, 10953.30, 234, 74.50, 159.49,
     224690.89, 71539.33, 153149.31, 51038.52, -35124.90, 8),
    (5, 10083897.65, 439601, 433849.25, 5751.75, 197.94, 74.44, 123.49,
     197609.97, 74317.15, 123494.37, 8103.41, -3871.99, 7),
    (6, 10262594.78, 402793, 347155.66, 55637.34, 124.24, 24.88, 99.36,
     111328.45, 22293.52, 89033.81, 69393.91, 27807.85, 4),
    (7, 9810463.05, 376756.72, 469388.45, -92631.73, 234, 175.5, 58.5,
     233244.22, 174933.16, 58311.05, 135125.88, 63578.68, 7),
]


def sample(row):
    month, cash, income, expenses, balance, used, gov, private, gross, bill, paid, pool, delta, queue = row
    s = plateau(money=cash, income=income, expenses=expenses, balance=balance,
                construction=234, construction_used=used, government_construction_used=gov,
                private_construction_used=private, construction_goods=gross, government_construction_goods=bill,
                investment_income=paid, investment_pool=pool, investment_pool_change=delta, queue_private=queue)
    s.date = Date(1849, month, 1)
    return s


def scan(s, last=None):
    previous = {"construction_funding": json.loads(json.dumps(last.history()))} if last else {}
    return derive(GD, world(s, wars=[]), previous).funding


def test_unused_capacity_does_not_create_a_windfall_or_double_bill_private_work():
    history = []
    for record in OBSERVATIONS:
        history.append(scan(sample(record), history[-1] if history else None))
    april, may, june, july = history
    assert april.refill_expense == july.refill_expense == 0
    assert 100_000 < june.refill_expense < 115_000
    assert 75 <= june.planned_public < 100  # previously 175.5
    assert abs(june.planned_public - may.planned_public) < 10
    assert abs(june.planned_public - july.planned_public) < 10
    assert june.target <= june.current
    assert april.paid_private_points == may.paid_private_points == 0
    assert 60 < june.paid_private_points <= 99.36
    assert june.paid_private_points * june.unit <= 89033.81
    assert june.stocks["private_net"] == pytest.approx(june.private_flow - 99.36 * june.unit)
    assert july.paid_private_points <= 58.5


@pytest.mark.parametrize("lost", [
    dict(queue_private=0), dict(private_construction_used=0), dict(investment_income=0),
    dict(investment_pool_change=-120_000), dict(investment_pool=0),
])
def test_private_evidence_expires_on_a_gap_or_missing_paid_work(lost):
    april = scan(sample(OBSERVATIONS[0]))
    may = scan(sample(OBSERVATIONS[1]), april)
    june = sample(OBSERVATIONS[2])
    june.date = Date(1849, 8, 1)
    assert not scan(june, may).paid_private_points
    june.date = Date(1849, 6, 1)
    june.country.update(lost)
    f = scan(june, may)
    assert f.private_points == f.paid_private_points == 0
    assert not f.paid_history


def test_repeated_settlements_cannot_finance_new_capacity():
    s = sample(OBSERVATIONS[0])
    s.country.update(balance=66000, money=30_000_000, income=522095.16)
    cold = scan(s)
    f = cold
    for _ in range(2):
        s.date = s.date.next_month()
        f = scan(s, f)
    assert f.paid_private_points > cold.private_points
    assert f.target <= max(cold.target, f.current)
    assert f.public_flow == pytest.approx(cold.public_flow)


def test_persistent_shortage_of_private_projects_returns_work_gradually():
    s = sample(OBSERVATIONS[0])
    s.country.update(money=40_000_000, investment_pool=20_000_000)
    f = scan(s)
    s.country.update(queue_private=0)
    plans = [f.planned_public]
    for _ in range(4):
        s.date = s.date.next_month()
        f = scan(s, f)
        plans.append(f.planned_public)
    assert plans[0] < plans[1] < plans[-1] == government_capacity(s.country)
    assert all(0 <= b - a <= 25.01 for a, b in zip(plans, plans[1:]))
