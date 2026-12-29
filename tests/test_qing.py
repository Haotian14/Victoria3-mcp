"""Regression cases from the 1.15.3 Qing opening and the earlier mid-game save."""

from dataclasses import replace

import pytest

from agent import gamedata, observe, runner
from agent.observe import IGRow, LawOption, LawRow, StateRow
from agent.strategy import construction, events, materials, politics, production, trade
from agent.strategy.allocation import Candidate, Cost, Ledger, coordinate
from agent.strategy.config import Decision
from agent.strategy.facts import derive, government_capacity
from agent.telemetry import metrics
from pipeline_support import prepare, snapshot, world
from test_strategy import _row


SECTOR = construction.SECTOR
IRON = "pm_iron_frame_buildings"
WOOD = "pm_wooden_buildings"
LAND = "lawgroup_land_reform"
TENANT = "law_tenant_farmers"


def forecast(**changes):
    country = dict(tag="CHI", construction=100, construction_used=100,
                   balance=100_000, money=10_000_000, income=200_000, expenses=100_000,
                   government_construction_goods=105_000, construction_goods=105_000,
                   government_construction_used=100, private_construction_used=0,
                   authority=1_000, bureaucracy=-110, private_allocation=.25, sol=9.65)
    s = snapshot(**{**country, **changes})
    s.government_queue = []
    s.prices = {g: dict(price=p, base=p, sell=sell, buy=buy) for g, p, sell, buy in (
        ("iron", 40, 300, 270), ("tools", 40, 250, 305),
        ("wood", 20, 9000, 9800), ("fabric", 20, 7000, 3500))}
    for i in (1, 2, 3):
        st = StateRow(i, i, str(i), 100, 20, 500, 10_000_000, None, unemployed=100_000)
        st.buildings[SECTOR] = _row(SECTOR, 1)
        st.buildings[SECTOR].current_pms = (WOOD,)
        s.states.append(st)
    return s


def candidate(sid, *, pm=None, points=25, building=SECTOR):
    args = dict(state=sid, building=building)
    if pm:
        args["pm"] = pm
    decision = Decision("set_pm" if pm else "build", args)
    return Candidate(f"{sid}:{pm or building}", "test", decision, 100, "1836.1.1",
                     Cost(points=0 if pm else points))


@pytest.mark.parametrize("used,share,expected", [
    (100, .25, 75), (0, .25, 100), (12, .25, 88), (90, None, 10), (80, 1.2, 20),
])
def test_lent_private_points_are_reclaimable_only_with_a_valid_allocation(used, share, expected):
    s = forecast(private_construction_used=used, private_allocation=share)
    assert government_capacity(s.country) == expected
    f = derive(gamedata.get(), world(s))
    assert (f.private_points, f.government_capacity) == (used, expected)


def test_first_conversion_checks_all_levels_and_the_other_input():
    gd, s = gamedata.get(), forecast()
    row = s.states[0].buildings[SECTOR]
    row.levels, row.queued = 2, 1
    assert materials.extra_inputs(gd, row, IRON) == {"iron": 150, "tools": 30}
    s.prices["iron"]["sell"] = 164
    assert not production.construction_pm_candidates(gd, s, {"urban_planning"})
    s.prices["iron"]["sell"] = 1000
    s.prices["tools"]["buy"] = 348
    assert not production.construction_pm_candidates(gd, s, {"urban_planning"})
    del s.prices["tools"]["buy"]
    assert not production.construction_pm_candidates(gd, s, {"urban_planning"})


def test_supply_is_reserved_only_for_approved_changes_and_never_spent_twice():
    gd, w = gamedata.get(), world(forecast())
    ledger = Ledger(gd, w, derive(gd, w))
    assert ledger.admit(candidate(1, pm=IRON)) is None
    reserved = ledger.demand.copy()
    assert reserved == {"iron": 50, "tools": 10}
    assert ledger.admit(candidate(2, pm=IRON))[0] == "supply"
    assert ledger.admit(candidate(1))[0] == "frame_change"
    assert ledger.demand == reserved
    assert ledger.admit(candidate(3)) is None
    assert ledger.admit(candidate(3, pm=IRON))[0] == "frame_change"
    assert ledger.demand["wood"] == 75


def test_queued_iron_frames_consume_headroom_before_the_next_conversion():
    gd, s = gamedata.get(), forecast()
    s.states[2].buildings[SECTOR].current_pms = (IRON,)
    s.states[2].buildings[SECTOR].queued = 1
    assert materials.outstanding(gd, s)["iron"] == 50
    assert not production.construction_pm_candidates(gd, s, {"urban_planning"})
    s.states[2].buildings[SECTOR].queued = 0
    assert len(production.construction_pm_candidates(gd, s, {"urban_planning"})) == 1


def test_buffer_is_limited_by_points_and_allows_short_alternative():
    gd, w = gamedata.get(), world(forecast(construction=25, construction_used=25,
                                          government_construction_used=25,
                                          construction_goods=25_000, government_construction_goods=25_000))
    facts = replace(derive(gd, w), project_speed=25)
    assert facts.queue_buffer >= 1
    first = candidate(1, points=400, building=construction.MINE)
    long = candidate(2, points=600, building=construction.TOOLS)
    short = candidate(3)
    result = coordinate(gd, w, facts, [first, long, short])
    assert result.approved == [first, short]
    assert [r.code for r in result.rejected] == ["queue"]


def test_qing_opening_expands_before_locking_the_queue_with_a_long_project():
    s = forecast(construction=22, construction_used=0, government_construction_used=0,
                 government_construction_goods=0, construction_goods=0, money=4_328_610,
                 income=178_000, expenses=162_702, balance=15_298)
    for st in s.states:
        st.buildings[construction.MINE] = _row(construction.MINE, 1)
    plan = prepare(s, researched={"urban_planning"})
    jobs = [d.args["building"] for d in plan.approved if d.kind == "build"]
    assert jobs[:2] == [SECTOR, SECTOR]
    assert plan.ledger["construction"]["additional_inputs"]["wood"] >= 150


def test_authority_reserve_is_shared_and_available_for_relief():
    gd, w = gamedata.get(), world(forecast(authority=300))
    ledger = Ledger(gd, w, derive(gd, w))

    def decree(sid, name="促进社会流动"):
        return Candidate(str(sid), "法令", Decision("set_decree", {"state": sid, "decree": name}),
                         70, "1836.1.1", Cost(authority=100))

    assert ledger.admit(decree(1)) is None
    assert ledger.admit(decree(2))[0] == "authority"
    assert ledger.admit(decree(3, "紧急救济")) is None


def test_reform_protects_grain_and_does_not_double_count_the_loss():
    s = forecast(law_enactment={"law": TENANT})
    s.laws[LAND] = LawRow(LAND, "law_serfdom", "农奴制", [])
    for key, levels in (("building_subsistence_rice_farm", 8300), ("building_subsistence_farm", 200)):
        s.states[0].buildings[key] = _row(key, levels)
    s.prices["grain"] = dict(buy=19000, sell=26000, price=13, base=20)
    s.trade_policies = {"grain": dict(Import="TariffsHigh", Export="SubventionsLow")}
    f = derive(gamedata.get(), world(s))
    assert f.grain_at_risk == 8400 and f.shortages["grain"] > 0
    assert {d.args["side"]: d.args["policy"] for d in trade.candidates(s)} == {
        "Import": "TariffsNone", "Export": "TariffsHigh"}
    s.laws[LAND].key = TENANT
    assert not derive(gamedata.get(), world(s)).grain_at_risk


def test_opium_is_not_treated_as_a_construction_supply_shortage():
    s = forecast(opium_unresolved=True)
    s.prices["opium"] = dict(price=87.5, base=50, buy=2118, sell=975)
    s.trade_policies = {"opium": dict(Import="TariffsLow", Export="TariffsNone")}
    assert [d.args for d in trade.candidates(s)] == [
        {"side": "Import", "policy": "TariffsMax", "goods": "opium"}]
    s.country["opium_unresolved"] = False
    assert not trade.candidates(s)


def test_event_uses_text_checks_and_preserves_the_last_unity_point():
    s = forecast()
    e = dict(key="opium_wars.1", options=[
        dict(option=4, text="我们不能得罪大不列颠。", enabled=True),
        dict(option=1, text="另一项", enabled=True, default=True)])
    assert events.pick(e, "CHI", s, 5) == 4
    assert events.pick(e, "CHI", s, 1) is None
    e["options"][0]["enabled"] = False
    assert events.pick(e, "CHI", s, 5) is None
    e.update(key="dt_society_events.3")
    e["options"].append(dict(option=3, enabled=True, text="现代制度应当采用现代方法。"))
    assert events.pick(e, "CHI", s, 4) == 3


def test_unfunded_police_cannot_block_a_viable_coalition_probe():
    s = forecast(legitimacy=100, institution_level_cost=4000)
    police = "lawgroup_policing"
    s.laws[LAND] = LawRow(LAND, "law_serfdom", "农奴制", [])
    s.laws[police] = LawRow(police, "law_no_police", "无警察", [])
    s.igs = [IGRow(0, "士大夫", .49, True, False), IGRow(3, "乡村民众", .085, False, False)]
    options = [
        LawOption(police, "law_dedicated_police", "警察", [], True, "", .5, .4, 0, .1),
        LawOption(LAND, TENANT, "佃农", [], False, observe.CHANCE_REQUIREMENT,
                  0, 0, .244, .756, {"乡村民众": 1, "士大夫": -1}),
    ]
    plan = prepare(s, options=options)
    assert not [i for i in plan.approved if i.kind == "enact_law"]
    assert [i.args["members"] for i in plan.approved if i.kind == "reform_government"] == [[0, 3]]
    s.laws["lawgroup_trade_policy"] = LawRow("lawgroup_trade_policy", "law_protectionism", "", [])
    assert not politics.forward_only(s, "lawgroup_trade_policy", "law_mercantilism")


def test_quiet_week_checks_the_treasury_without_scanning_the_provinces(monkeypatch):
    s = forecast(population=400_000_000, radicals=20_000_000, investment_pool=5_000_000)
    monkeypatch.setattr(observe, "country", lambda b: (s.name, s.country, s.tax_level, None, s.date))
    monkeypatch.setattr(runner.Actions, "events", lambda self: [])
    monkeypatch.setattr(runner.perception, "capture", lambda *a, **kw: pytest.fail("full scan"))
    samples = []
    monkeypatch.setattr(runner, "record_fiscal", lambda snap, mem, note, cadence: samples.append(metrics(snap)))
    runner.monitor(None, runner.Memory(), print)
    assert samples[0]["radical_share"] == .05
    assert samples[0]["construction_utilization"] == 1 and samples[0]["investment_pool"] == 5_000_000
    s.country["money"] = 0
    with pytest.raises(runner.FiscalStop):
        runner.monitor(None, runner.Memory(), print)
