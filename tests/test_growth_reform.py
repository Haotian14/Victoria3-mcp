"""Public payroll during the last checkpoint of Qing land reform."""
import pytest

from agent.game import Date
from agent.observe import LawRow
from agent.strategy.allocation import Ledger
from agent.strategy.facts import derive
from pipeline_support import world
from test_growth import GD, plateau


LAND = "lawgroup_land_reform"
TENANT = "law_tenant_farmers"
VOTE = dict(law=TENANT, phase="enactment_phase_2", phase_number=2, remaining_days=16, success=.54)
MARCH = dict(construction_funding=dict(unit=1190.43979006, public_flow=115480.656018,
                                       private_flow=85544.427706))


def april(**changes):
    # qing-peace, 1839.4.1. The province layout is synthetic, and the
    # national figures and upcoming vote are from the recorded campaign.
    values = dict(money=13681987.74, balance=-21167.25, income=330892.45, expenses=352059.70,
                  construction=156.99, construction_used=156.99, government_construction_used=117.74,
                  private_construction_used=39.24, construction_goods=184293.06,
                  government_construction_goods=138219.80, investment_pool=8975254.68,
                  investment_pool_change=40201.51, investment_income=46073.26, queue_private=9,
                  government_wages=48506.71, military_wages=30834.78, law_enactment=dict(VOTE))
    s = plateau(**dict(values, **changes))
    s.date = Date(1839, 4, 1)
    s.laws[LAND] = LawRow(LAND, "law_serfdom", "农奴制", [])
    return s


def funding(s):
    return derive(GD, world(s), MARCH).funding


def test_final_vote_prices_only_the_uncovered_part_of_payroll():
    w = world(april())
    f = derive(GD, w, MARCH)
    base = derive(GD, world(april(law_enactment=None)), MARCH)
    result, ordinary = f.funding, base.funding
    assert result.payroll_shock_weekly == pytest.approx((48506.71 + 30834.78) * .33)
    assert result.payroll_reserve_weekly == pytest.approx(3733.42, abs=.02)
    assert result.target == pytest.approx(ordinary.target - result.payroll_reserve_weekly / result.unit)
    assert result.target > result.current
    assert result.private_points == ordinary.private_points
    assert result.planned_public == ordinary.planned_public
    assert result.history() == ordinary.history()
    assert Ledger(GD, w, f).public_bills == Ledger(GD, w, base).public_bills
    # The following observation contains the new payroll. A stale vote must
    # not count it a second time, and cancellation releases it immediately.
    s = april(government_wages=64457.13, military_wages=40773.46)
    s.laws[LAND].key = TENANT
    assert funding(s).payroll_shock_weekly == ordinary.payroll_reserve_weekly == 0


def test_existing_margin_and_cash_headroom_are_not_reserved_twice():
    # Plenty of cash, including the ordinary bounded draw.
    f = funding(april(money=24_000_000))
    assert f.payroll_shock_weekly > 0 and f.payroll_reserve_weekly == 0
    # If there is no headroom, the existing four percent margin still applies.
    s = april(money=5_800_000)
    f = funding(s)
    margin = (s.country["income"] - s.country["investment_income"]) * .04
    assert f.payroll_reserve_weekly == pytest.approx(f.payroll_shock_weekly - margin)
    assert f.target >= f.current


@pytest.mark.parametrize("changes", [
    dict(law=None), dict(law="law_professional_army"), dict(phase=None),
    dict(phase="enactment_phase_1"), dict(phase_number=None), dict(phase_number=1),
    dict(remaining_days=None), dict(remaining_days=-1), dict(remaining_days=31),
    dict(success=0), dict(success=None),
])
def test_earlier_or_incomplete_votes_do_not_constrain_growth(changes):
    assert funding(april(law_enactment=dict(VOTE, **changes))).payroll_shock_weekly == 0


def test_missing_law_or_payroll_and_other_countries_are_unaffected():
    s = april()
    s.laws.clear()
    assert funding(s).payroll_shock_weekly == 0
    for key in ("government_wages", "military_wages"):
        for value in (None, -1, float("nan")):
            assert funding(april(**{key: value})).payroll_shock_weekly == 0
    assert funding(april(tag="PRU")) is None
