"""Paper and public spending regressions from the 1.15.3 Qing campaign."""
from dataclasses import replace

import pytest

from agent import gamedata
from agent.strategy import production
from agent.strategy.construction import ADMIN, UNIVERSITY
from agent.strategy.facts import derive
from pipeline_support import world
from test_qing import forecast
from test_strategy import _row


GD = gamedata.get()
CURRENT = "pm_horizontal_drawer_cabinets"


def offices(**changes):
    s = forecast(**dict({"bureaucracy": 10, "balance": 20000}, **changes))
    s.prices["paper"] = dict(price=30., base=30., buy=1000., sell=1000.)
    for st in s.states:
        office = st.buildings[ADMIN] = _row(ADMIN, 5)
        office.current_pms = (CURRENT,)
    return s


def choose(s, **changes):
    w = world(s, researched={"central_archives", "centralization"})
    facts = replace(derive(GD, w), **changes)
    return [item.args["state"] for item in production.administration_candidates(GD, w, facts)]


def test_1852_paper_shock_is_not_funded_by_a_prospective_institution():
    # qing-v4, 1852.2.1 budget and paper market. A one-week upswing
    # preceded 48k of additional weekly government purchases.
    s = offices(income=368833.56, expenses=363296.52, money=13400960.58,
                balance=5537.04, bureaucracy=9.87, investment_income=33139.14)
    s.prices["paper"].update(price=36.53, buy=3404.3, sell=2638.)
    assert not choose(s, bureaucracy_target=4500)
    # Even ample cash cannot buy a paper-intensive upgrade at this price.
    s.country["balance"] = 100000
    assert not choose(s, bureaucracy_target=4500)
    # Genuine losses warrant one small corrective switch, even in deficit.
    s.country.update(balance=-12000, bureaucracy=-45.)
    assert choose(s, bureaucracy_target=4500) == [1]
    s.states[0].buildings[ADMIN].queued = 1
    assert not choose(s, bureaucracy_target=4500)


def test_tax_capacity_adds_only_its_share_of_missing_revenue():
    s = offices(bureaucracy=450.)
    poor, rich = s.states[:2]
    poor.tax_capacity = rich.tax_capacity = 50
    # Each upgrade can recover up to 25 units. A huge gap with low yield
    # recovers less tax than a small, fully addressable one.
    poor.tax_capacity_usage, poor.uncollected_tax_amount = 1050, 10000
    rich.tax_capacity_usage, rich.uncollected_tax_amount = 75, 2000
    assert choose(s) == [2]
    # No speculative tax gains in the cash budget.
    s.country["balance"] = 2000
    assert not choose(s)


def test_price_rise_on_the_existing_public_bill_can_veto_a_small_switch():
    s = offices(bureaucracy=450., balance=6000)
    assert choose(s) == [1]
    university = s.states[0].buildings[UNIVERSITY] = _row(UNIVERSITY, 100)
    university.current_pms = ("pm_scholastic_education",)
    assert not choose(s)
    s.country["balance"] = 12000
    assert choose(s) == [1]
    # One-off cash and a large investment fund are not operating revenue.
    s.country.update(money=100_000_000, investment_pool=100_000_000, balance=-500)
    assert not choose(s)


def test_paper_headroom_is_shared_across_states_and_queued_levels():
    s = offices()
    assert choose(s) == [1, 2]
    s.states[2].buildings[ADMIN].queued = 1
    assert choose(s) == [1]
    s.states[2].buildings[ADMIN].queued = 0
    s.prices["paper"].update(buy=1160, price=33.6)
    assert not choose(s)


@pytest.mark.parametrize("unknown", ["price", "base", "buy", "sell"])
def test_unknown_paper_market_cannot_justify_upgrades_even_during_deficit(unknown):
    s = offices(bureaucracy=-1000)
    s.prices["paper"][unknown] = None
    assert not choose(s)


def test_future_laws_cannot_use_the_emergency_allowance():
    s = offices(bureaucracy=600.)
    assert not choose(s, bureaucracy_target=4500)
    assert choose(s, bureaucracy_target=4500, enacting="law_public_schools")
    s.country["balance"] = -500
    assert not choose(s, bureaucracy_target=4500, enacting="law_public_schools")
