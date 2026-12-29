"""Check the net fiscal cost of leaving the Canton system before a promise."""
import pytest

from agent.game import Date
from agent.memory import Memory
from agent.observe import LawRow
from agent.strategy import decrees, plan, trade_reform
from agent.strategy.facts import derive
from pipeline_support import world
from test_qing import forecast
from test_qing_late import GD, law


GROUP = "lawgroup_trade_policy"
EXIT = "law_protectionism"


def canton(**overrides):
    # 1848.10. The summed revenue and powers are measured. The three tax
    # districts stand in for the heavily overloaded provinces in the live save.
    fields = dict(legitimacy=100, income=408502.64, investment_income=70000,
                  expenses=402837, balance=5665.64, money=10500000,
                  construction_goods=140000, government_construction_goods=70000,
                  authority=208.25, authority_base=850., authority_mult=.40, authority_income=1253.)
    s = forecast(**{**fields, **overrides})
    s.date = Date(1848, 10, 1)
    s.laws[GROUP] = LawRow(GROUP, "law_canton_system", "", [])
    for state in s.states:
        state.tax_capacity = 500.
        state.tax_capacity_usage = 2000.
        state.taxation_revenue = 183355 / 3
        state.tax_capacity_mult = .15
    return s


def trade_world(s):
    return world(s, options=[law(GROUP, EXIT)], wars=[], plays=[])


def test_live_revenue_and_authority_exposure_and_preparation():
    s = canton()
    w = trade_world(s)
    quote = trade_reform.estimate(w, EXIT)
    assert quote.weekly_loss == pytest.approx(183355 * .15 / 1.15)
    assert quote.authority_loss == pytest.approx(223.75)
    assert quote.authority_after == pytest.approx(-15.50)
    assert not quote.allowed and quote.confidence == "high" and not quote.reserve_weekly
    assert trade_reform.estimate(w, EXIT, committed=True).allowed
    assert trade_reform.estimate(w, EXIT, petition=True).allowed
    f = derive(GD, w)
    assert f.authority_at_risk == pytest.approx(223.75) and not f.pending_weekly
    s.states[1].decrees = ("促进社会流动",)
    choices = decrees.candidates(trade_world(s), authority_at_risk=f.authority_at_risk)
    assert [d.kind for d in choices] == ["remove_decree"]
    assert not any(d.kind == "enact_law" for d in plan.prepare(GD, w, Memory()).approved)
    s.country["authority"] += 80
    p = plan.prepare(GD, trade_world(s), Memory())
    assert any(d.kind == "enact_law" and d.args["law"] == EXIT for d in p.approved)


@pytest.mark.parametrize("days,phase,chance,imminent", [
    (1, 2, .35, True), (31, 2, .35, True), (32, 2, .35, False), (1, 1, .35, False), (1, 2, 0., False)])
def test_only_an_imminent_final_vote_reserves_new_outlays(days, phase, chance, imminent):
    s = canton(law_enactment=dict(law=EXIT, phase=f"enactment_phase_{phase}",
                                  phase_number=phase, remaining_days=days, success=chance))
    w = world(s, commitments=[dict(law="law_other", partner="GBR", weekly=800, status="pending", name="x")])
    f = derive(GD, w)
    quote = f.trade_reform
    assert quote.enacting and quote.allowed and quote.imminent == imminent
    assert f.pending_weekly == pytest.approx(800 + (quote.weekly_loss if imminent else 0))
    assert f.authority_at_risk == pytest.approx(223.75 if imminent else 0.)
    s.laws[GROUP] = LawRow(GROUP, EXIT, "", [])
    assert trade_reform.estimate(trade_world(s), EXIT) is None


@pytest.mark.parametrize("fault", ["income", "authority", "cost", "treasury", "missing_tax"])
def test_unverified_losses_are_not_financed_by_investment_income(fault):
    s = canton(authority=500)
    if fault == "income":
        s.country["investment_income"] = s.country["income"]
    elif fault == "authority":
        s.country["authority_income"] = 800
    elif fault == "cost":
        s.country["construction_goods"] = None
    elif fault == "treasury":
        s.country["money"] = 10000
    else:
        s.states[0].taxation_revenue = None
    assert not trade_reform.estimate(trade_world(s), EXIT).allowed


def test_slack_capacity_can_absorb_the_change_without_losing_tax():
    s = canton(authority=500)
    for state in s.states:
        state.tax_capacity_usage = 120
    result = trade_reform.estimate(trade_world(s), EXIT)
    assert result.allowed and result.weekly_loss == 0 and result.affected_states == 0
    assert trade_reform.estimate(trade_world(s), "law_interventionism") is None
