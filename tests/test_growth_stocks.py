"""Reconcile changes of treasury and investment pool over game months."""
import json
from datetime import date

import pytest

from agent.game import Date
from agent.strategy import growth
from agent.strategy.facts import derive
from pipeline_support import world
from test_growth import GD, plateau


def test_period_length_transfers_and_invalid_intervals():
    old = dict(stocks=dict(day=100, cash=1000000, pool=2000000,
                           public_net=1000, private_net=-2000))
    # A bill moving from one account to another consumes no additional funds.
    assert growth.stock_misses(old, 128, 1012000, 1984000) == ((0, 0),)
    losses = growth.stock_misses(old, 131, 1000000, 2000000 - 3000 * 31 / 7)
    assert losses[0] == pytest.approx((1000, 1000))
    for day in (70, 100, 107, 161):
        assert not growth.stock_misses(old, day, 0, 0)


def january():
    # qing-journal 1853.1.1. The month's initial weekly surplus masks a
    # persistent fall in the pool even after netting out public receipts.
    s = plateau(money=15248763.51, balance=30549.27, income=526444.19, expenses=495894.92,
                construction=242.77, construction_used=242.77, government_construction_used=49.34,
                private_construction_used=193.42, government_construction_goods=48698.61,
                construction_goods=239599.57, investment_pool=36023212.63,
                investment_pool_change=-82751.73, investment_income=190898.56,
                queue_private=13, queue_government=2)
    s.date = Date(1853, 1, 1)
    return s


def forecast(s, old):
    # Session checkpoints encode tuples as lists.
    previous = {"construction_funding": json.loads(json.dumps(old))}
    return derive(GD, world(s, wars=[]), previous).funding


def test_extra_pool_spending_reduces_only_discretionary_draw_and_expires():
    # Recorded stocks and modelled weekly net flows at the start of each
    # month. Simulate the same save/reload history used by the controller.
    old = dict(unit=1060.0945, public_flow=82960.23, private_flow=129722.79)
    s = january()
    baseline = forecast(s, old)
    for month, cash, pool, public, private in (
        (8, 14270173, 40002260, -22800, 7518),
        (9, 14322666, 39519275, -23223, 7456),
        (10, 14618170, 38670234, -24863, 4684),
        (11, 14746932, 38490574, -24446, -4064),
        (12, 14801805, 37854616, -24282, -20224),
    ):
        day = date(1852, month, 1).toordinal()
        old["misses"] = growth.stock_misses(old, day, cash, pool)
        old["stocks"] = dict(day=day, cash=cash, pool=pool, public_net=public, private_net=private)
    f = forecast(s, old)
    assert 200 < f.target < baseline.current < baseline.target
    assert 0 < f.private_draw_cut < f.private_flow
    assert f.public_draw_cut == 0 and f.private_flow == baseline.private_flow
    assert f.public_flow == baseline.public_flow and f.draw == baseline.draw
    assert f.planned_public * f.unit <= f.public_flow + f.draw + .01
    for _ in range(3):
        s.date = s.date.next_month()
        elapsed = (date(s.date.year, s.date.month, 1).toordinal() - f.stocks["day"]) / 7
        s.country["money"] += f.stocks["public_net"] * elapsed
        s.country["investment_pool"] += f.stocks["private_net"] * elapsed
        f = forecast(s, f.history())
    assert len(f.misses) == growth.STOCK_WINDOW
    assert f.private_draw_cut == pytest.approx(0, abs=.01)
    assert f.target > f.current


def test_single_shock_ignored_and_persistent_public_losses_capped():
    s = january()
    baseline = forecast(s, {})
    old = baseline.history()
    old["stocks"]["day"] -= 28
    old["stocks"]["cash"] += 10_000_000
    old["misses"] = [(0., 0.)] * 4
    shock = forecast(s, old)
    assert shock.public_draw_cut == shock.private_draw_cut == 0
    old["misses"] = [(1_000_000., 0.)] * 4
    sustained = forecast(s, old)
    assert sustained.public_draw_cut == pytest.approx(baseline.draw)
    assert sustained.draw == 0
    assert sustained.public_flow == pytest.approx(baseline.public_flow)
    assert sustained.private_draw_cut == 0
