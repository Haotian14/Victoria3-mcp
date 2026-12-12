"""Core strategy unit tests (generic, non-hardcoded rules)."""

from agent.game import Date
from agent.gamedata import GameData
from agent.observe import BuildingRow, LawOption, LawRow, Snapshot, StateRow, WorldSnapshot
from agent.strategy import budget, decrees, events, operations, politics, production, research, trade


def _snap(tax_level: str = "Medium", **country) -> Snapshot:
    base = {
        "money": 1_000_000.0, "gold_limit": 5_000_000.0, "income": 100_000.0, "expenses": 90_000.0,
        "balance": 10_000.0, "construction": 20.0, "construction_used": 20.0, "queue_government": 0.0,
        "tax_waste": 0.0, "legitimacy": 70.0,
    }
    base.update(country)
    return Snapshot(
        date=Date(1836, 1, 1), name="测试", country=base, tax_level=tax_level,
        researching=None, laws={}, prices={}, states=[],
    )


def _row(key: str, levels: int = 0, can_queue: bool = True, employed: float = 0.0, wage: float = 120.0,
         employment: float | None = 1.0) -> BuildingRow:
    return BuildingRow(
        key=key, path=[], levels=levels, queued=0, employment=employment, profitability=None,
        cash=None, can_queue=can_queue, wage_rate=wage if levels else None, employed=employed,
    )


def test_budget_lowers_tax_on_surplus_or_distress():
    s = _snap(money=5_000_000.0, income=80_000.0, expenses=50_000.0, balance=30_000.0, legitimacy=80.0)
    d = budget.decide(s)
    assert d is not None and d.kind == "set_tax" and d.args["level"] == "Low"


def test_budget_emergency_blocks_spending():
    s = _snap(money=100.0, expenses=50_000.0, income=10_000.0, balance=-40_000.0, legitimacy=80.0)
    assert budget.emergency(s)
    assert budget.government_wage_level(s, False) == "Low"


def test_events_generic_scoring_and_loan_ban():
    s = _snap(money=5_000_000.0, income=80_000.0, expenses=50_000.0, balance=30_000.0)
    ev = {
        "key": "generic.1",
        "options": [
            {"option": 0, "enabled": True, "default": True, "text": "借款 100K", "desc": "take loan"},
            {"option": 1, "enabled": True, "default": False, "text": "增加创新与识字", "desc": "提高教育"},
        ],
    }
    assert events.pick(ev, snap=s) == 1


def test_events_law_checkpoint_prefers_advance():
    ev = {
        "key": "law_events.1",
        "options": [
            {"option": 0, "enabled": True, "default": True, "text": "辩论拖延", "desc": "受阻"},
            {"option": 1, "enabled": True, "default": False, "text": "推进通过", "desc": "增加支持"},
        ],
    }
    assert events.pick(ev) == 1


def test_trade_responds_to_shortage_and_oversupply():
    s = _snap(money=5_000_000.0, balance=30_000.0)
    s.prices = {
        "iron": {"price": 60.0, "base": 40.0, "buy": 200.0, "sell": 100.0},
        "wood": {"price": 14.0, "base": 20.0, "buy": 50.0, "sell": 200.0},
    }
    s.trade_policies = {
        "iron": {"Import": "TariffsLow", "Export": "TariffsLow"},
        "wood": {"Import": "TariffsLow", "Export": "TariffsLow"},
    }
    decisions = trade.candidates(s)
    pairs = {(d.args["goods"], d.args["side"], d.args["policy"]) for d in decisions}
    assert ("iron", "Import", "TariffsNone") in pairs
    assert ("iron", "Export", "TariffsHigh") in pairs


def test_research_respects_prerequisites():
    gd = GameData()
    decisions = research.candidates(gd, researched=set(), researching=None)
    assert decisions
    for d in decisions:
        prereqs = set(gd.techs[d.args["tech"]].get("prereqs") or ())
        assert prereqs == set()


def test_peace_cuts_share_one_fiscal_limit():
    army = [dict(name=str(n), type="regular", group="infantry", regular=n,
                 expected_regular=n, expected_conscripts=0) for n in (483, 2)]
    for balance, limit in [(16311, 0), (-6000, 2), (-50000, 5)]:
        s = _snap(tag="CHI", army_size=485, balance=balance)
        w = WorldSnapshot.capture(s, wars=[], army=army)
        cuts = [d for d in operations.military(w) if d.kind == "disband"]
        assert len(cuts) == limit


def test_commitment_cannot_override_slow_progress_or_two_setbacks():
    from pipeline_support import prepare
    s = _snap(tag="CHI")
    trade = LawOption("lawgroup_trade_policy", "law_mercantilism", "", [], True, "", .05, 0, .09, .86)
    land = LawOption("lawgroup_land_reform", "law_tenant_farmers", "", [], True, "", .4, .1, .1, .4)
    s.laws = {o.group: LawRow(o.group, "old", "", []) for o in (trade, land)}
    assert politics.commitment_target(s, [trade]) is None
    p = prepare(s, options=[trade, land], commitments=[dict(law=trade.key, status="active")])
    assert [i.args["law"] for i in p.approved if i.kind == "enact_law"] == [land.key]
    s.country["law_enactment"] = dict(law=trade.key, success=.05, advance=0, stall=.133, setbacks=2)
    assert any(i.kind == "stop_enacting" for i in prepare(s).approved)
    s.country["law_enactment"]["advance"] = .15
    assert not any(i.kind == "stop_enacting" for i in prepare(s).approved)


def test_current_methods_and_decrees_are_filtered_before_allocation():
    gd, s = GameData(), _snap(tag="CHI", authority=500)
    st = StateRow(0, 1, "one", 100, 20, 100, 10000000, None)
    s.states = [st]
    st.decrees = ("促进社会流动",)
    assert not decrees.candidates(s)
    key = production.LOGGING
    st.buildings[key] = _row(key, 2)
    s.prices["tools"] = dict(price=100, sell=100)
    methods = production.candidates(gd, s, {"steelworking"})
    assert len(methods[0].args["acceptable"]) == 2
    st.buildings[key].current_pms = tuple(d.args["acceptable"][-1] for d in methods)
    assert not production.candidates(gd, s, {"steelworking"})


def test_frame_upgrades_follow_observed_price_and_supply_without_downgrading():
    gd, s = GameData(), _snap()
    s.prices["iron"] = dict(price=46, sell=10)
    for i, frame in enumerate(("steel_frame", "iron_frame", "wooden", "wooden")):
        st = StateRow(i, i, str(i), 100, 20, 100, 10000000, None)
        st.buildings[production.SECTOR] = _row(production.SECTOR, 1)
        st.buildings[production.SECTOR].current_pms = (f"pm_{frame}_buildings",)
        s.states.append(st)
    changes = production.construction_pm_candidates(gd, s, {"urban_planning"})
    assert [d.args["state"] for d in changes] == [2]
    s.prices["iron"]["price"] = 49
    assert not production.construction_pm_candidates(gd, s, {"urban_planning"})
