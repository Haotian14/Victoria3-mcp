"""Persist actual administrative demand without carrying a stale political decision."""
from dataclasses import replace
import json

import pytest

from agent.game import Date
from agent.observe import IGRow, LawRow
from agent.strategy import config, politics
from agent.strategy.config import Decision
from agent.strategy.construction import ADMIN
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from pipeline_support import world
from test_administration import offices
from test_qing_late import GD, ECONOMY, law


def available():
    # Approximates the measured bureaucracy needed on the 1851 journal branch.
    s = offices(bureaucracy=-2.8, bureaucracy_income=12912, institutions=0, legitimacy=100)
    s.date = Date(1851, 1, 1)
    s.laws[ECONOMY] = LawRow(ECONOMY, "law_traditionalism", "", [])
    s.igs = [IGRow(0, "士大夫", .56, True, False)]
    opt = law(ECONOMY, "law_interventionism", success=.633, advance=.31, stall=.056)
    return s, opt


def test_reform_goal_survives_hidden_choices_and_reprices_population():
    s, opt = available()
    first = derive(GD, world(s, options=[opt]))
    assert first.reform_target == first.bureaucracy_target == pytest.approx(4804.93, abs=.01)
    assert politics.institution_block(s, opt)
    s.country.update(law_enactment={"law": "law_anti_strike_laws"}, bureaucracy_income=13600,
                     bureaucracy=100)
    prior = json.loads(json.dumps({"reform_basis": first.reform_basis}))
    for i in (1, 6, 11, 18):
        s.date = Date(1851 + i // 12, i % 12 + 1, 1)
        next_month = derive(GD, world(s), prior)
        assert next_month.reform_target == next_month.bureaucracy_target == 5000
        assert next_month.reform_basis == first.reform_basis
        prior = {"reform_basis": next_month.reform_basis}
    s.date = Date(1852, 8, 1)
    expired = derive(GD, world(s), prior)
    assert not expired.reform_target and expired.bureaucracy_target == 500
    assert expired.reform_basis is None


@pytest.mark.parametrize("case", ["invalid", "low_chance", "achieved", "government", "other_tag",
                                   "missing_income", "missing_cost", "option_vanished", "future"])
def test_old_opportunity_cannot_authorize_unsupported_work(case):
    s, opt = available()
    prior = {"reform_basis": derive(GD, world(s, options=[opt])).reform_basis}
    s.date = Date(1851, 2, 1)
    s.country.update(law_enactment={"law": "law_professional_army"})
    opts = []
    if case in ("invalid", "low_chance", "option_vanished"):
        s.country["law_enactment"] = None
        if case != "option_vanished":
            opts = [replace(opt, valid=False) if case == "invalid" else
                    replace(opt, success=0, advance=0, stall=.97)]
    elif case == "achieved":
        s.laws[ECONOMY] = LawRow(ECONOMY, opt.key, "", [])
    elif case == "government":
        s.igs[0].in_gov = False
    elif case == "other_tag":
        s.country.update(tag="FRA")
    elif case == "missing_income":
        s.country.update(bureaucracy_income=None)
    elif case == "missing_cost":
        s.country.update(institutions=None)
    elif case == "future":
        s.date = Date(1850, 12, 1)
    facts = derive(GD, world(s, options=opts), prior)
    assert not facts.reform_target and facts.reform_basis is None


def test_active_bill_has_live_demand_but_never_grants_permission_to_enact_again():
    s, opt = available()
    s.country["law_enactment"] = {"law": opt.key}
    f = derive(GD, world(s))
    assert f.enacting == opt.key and f.reform_target > 4800
    assert politics.institution_block(s, opt)
    s.laws[ECONOMY] = LawRow(ECONOMY, opt.key, "", [])
    assert derive(GD, world(s), {"reform_basis": f.reform_basis}).reform_target == 0


def test_whole_state_conversion_cannot_use_lower_or_unknown_cost_than_materials():
    s = offices()
    w = world(s, researched={"central_archives", "centralization"})
    pm = next(k for k, n in config.cfg()["production"]["administration"].items() if n == 65)
    def order(**extra):
        d = Decision("set_pm", dict(state=1, building=ADMIN, pm=pm, **extra))
        return intent(GD, w, d, "行政", 210)
    initial = order()
    assert initial.cost.weekly > 0
    assert order(weekly_reservation=0).cost == initial.cost
    bigger = order(weekly_reservation=initial.cost.weekly + 750)
    assert bigger.cost.weekly == initial.cost.weekly + 750
    assert bigger.key == initial.key
    for value in (-1, None, float("nan")):
        assert order(weekly_reservation=value).blocked



def budgeted_offices():
    s, opt = available()
    s.country.update(bureaucracy=100, queue_private=5, queue_government=0, investment_pool=1000000,
                     investment_pool_change=20000, investment_income=0, private_allocation=.25, bureaucracy_income=13000)
    s.prices["paper"].update(sell=3600., buy=3600.)
    for i, state in enumerate(s.states):
        state.tax_capacity = 100
        state.tax_capacity_usage = 900
        state.uncollected_tax_amount = 2000 * (i + 1)
        state.taxation_revenue = 2000
    return s, opt


def boosted(s, opt, wars=None):
    from agent.strategy import construction

    w = world(s, researched={"centralization", "central_archives"}, wars=wars or [], options=[opt])
    f = derive(GD, w, {"date": "1850.12.1", "goods": s.prices})
    orders = construction.candidates(GD, w, w.researched, w.costs, f)
    return w, [intent(GD, w, d, "建造", d.score) for d in orders if d.args["goal"] == "改革行政"]


def test_one_funded_office_prices_pending_inputs_and_cannot_stack_reform_conversion():
    s, opt = budgeted_offices()
    w, picked = boosted(s, opt)
    project, = picked
    assert project.args["state"] == 3 and project.cost.points == 100
    assert project.cost.weekly == project.args["weekly_reservation"] > 600
    assert "reform_paper" in project.conflicts
    change = Decision("set_pm", dict(state=1, building=ADMIN, pm="pm_vertical_filing_cabinets",
                                     weekly_reservation=1800, reservation_source="reform"))
    conversion = intent(GD, w, change, "行政", 210)
    assert set(project.conflicts) & set(conversion.conflicts) == {"reform_paper"}


@pytest.mark.parametrize("case", ["price", "demand", "cash", "deficit", "sufficient", "queue", "war",
                                   "employment", "wages", "tax", "materials", "staffing_unknown", "blocked"])
def test_no_special_office_priority_without_real_need_market_and_cash(case):
    s, opt = budgeted_offices()
    if case == "price":
        s.prices["paper"].update(price=36.53)
    elif case == "demand":
        s.prices["paper"].update(buy=4318.)
    elif case == "cash":
        s.country["money"] = 500
    elif case == "deficit":
        s.country["balance"] = -1
    elif case == "sufficient":
        s.country["bureaucracy"] = 5200
    elif case == "queue":
        s.states[0].buildings[ADMIN].queued = 1
    elif case == "blocked":
        opt = replace(opt, valid=False)
    else:
        for state in s.states:
            row = state.buildings[ADMIN]
            if case == "employment":
                row.employment = .82
            if case == "staffing_unknown":
                row.employment = None
            if case == "materials":
                row.current_pms = ("pm_vertical_filing_cabinets",)
            if case == "wages":
                for b in state.buildings.values():
                    b.wage_rate = None
            if case == "tax":
                state.uncollected_tax_amount = None
    _, picks = boosted(s, opt, wars=[{"name": "defending"}] if case == "war" else [])
    assert not picks



@pytest.mark.parametrize("changed", ["approval", "radicalizers", "none"])
def test_revalidate_political_risk_before_enactment(monkeypatch, changed):
    from agent import executor, observe
    from pipeline_support import live

    s, opt = available()
    s.country.update(bureaucracy=7000, bureaucracy_income=19000)
    proposed = replace(opt, projected_approval={"士大夫": 1})
    w = world(s, options=[proposed])
    decision = Decision("enact_law", {"law": opt.key})
    item = intent(GD, w, decision, "法律", 220)
    live(monkeypatch, s)
    monkeypatch.setattr(observe, "laws", lambda b: s.laws)
    refreshed = replace(proposed, projected_approval={"士大夫": -2 if changed == "approval" else 1},
                        radicalizers=("士大夫",) if changed == "radicalizers" else ())
    monkeypatch.setattr(observe, "law_options", lambda *a, **kw: [refreshed])
    if changed == "none":
        assert executor.refresh(None, w, item)[1] == item
    else:
        with pytest.raises(ValueError, match="立法可行性"):
            executor.refresh(None, w, item)
