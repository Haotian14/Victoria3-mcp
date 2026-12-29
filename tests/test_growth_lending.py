"""Government completions and temporary private use in the Qing growth run."""
from dataclasses import replace

import pytest

from agent.game import Date
from agent.strategy import construction
from agent.strategy.allocation import Ledger
from agent.strategy.facts import derive
from pipeline_support import world
from test_growth import GD, plateau
from test_qing import candidate


def june(**changes):
    # qing-growth 1844.6.1 national figures. Synthetic projects reproduce
    # the logged calendar after the first logging camp was admitted.
    values = dict(money=17718189.11, income=458219.03, expenses=443184.53, balance=15034.49,
                  construction=212., construction_used=212., government_construction_used=74.29,
                  private_construction_used=137.70, government_construction_goods=79023.06,
                  construction_goods=225483.84, queue_government=4, queue_private=12,
                  investment_pool=11139859.61, investment_pool_change=-50425.37,
                  investment_income=146458.52, private_allocation=.25)
    s = plateau(**dict(values, **changes))
    s.date = Date(1844, 6, 1)
    s.government_queue = [dict(state_id=i % 3 + 1, building=construction.MINE,
                               under_construction=True, points=24.75, weeks_left=weeks)
                          for i, weeks in enumerate((2, 2, 18, 10))]
    w = world(s, wars=[{"name": "war"}])
    f = derive(GD, w, {"construction_funding": {"unit": 1159}})
    return w, f, Ledger(GD, w, f)


def project(state=1, points=400):
    return replace(candidate(state, points=points, building=construction.MINE), expires="1844.6.1")


def test_replace_two_early_completions_without_filling_the_private_slots():
    w, f, ledger = june()
    assert 90 < f.government_capacity < 91
    assert ledger.public_bills == [100, 99, 50, 50, 50]
    assert not ledger.admit(project())
    assert ledger.public_bills == [125, 124, 75, 75, 75]
    assert ledger.admit(project(2))[0] == "private_slots"
    assert len(ledger.work) == 5 and not ledger.waiting
    # The temporary peak must pass the treasury guard at the actual price.
    report = ledger.report()
    assert report["projected_balance"] == pytest.approx(
        w.country["balance"] + ledger.billed - 125 * f.unit_cost)
    assert report["projected_runway"] > 52


def test_peak_exception_requires_later_work_and_sufficient_current_funding():
    _, _, ledger = june()
    previous = ledger.public_bills.copy()
    assert ledger.admit(project(points=25))[0] == "private_slots"
    changed, _, _ = june(balance=-5000.)
    assert ledger.admit(project(), live=changed)[0] == "private_slots"
    assert ledger.public_bills == previous and len(ledger.work) == 4


def test_crossing_the_pool_reserve_does_not_swing_the_whole_public_queue():
    reserve = 8 * 146458.52
    high = june(investment_pool=reserve + 1)[1]
    low = june(investment_pool=reserve - 1)[1]
    assert 0 < low.funding.private_points <= high.funding.private_points
    assert abs(high.government_capacity - low.government_capacity) < .01
    # Below the reserve, only covered recurring purchases can keep slots.
    partial = june(investment_pool=400_000)[1]
    assert partial.funding.private_points * partial.unit_cost == pytest.approx(50_000)
    _, empty, ledger = june(investment_pool=0)
    assert empty.funding.private_points == 0
    assert low.government_capacity < empty.government_capacity == ledger.legal_capacity
