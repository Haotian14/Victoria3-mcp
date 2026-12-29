"""Native Qing crisis observations from the 1.15.3 campaigns."""
from dataclasses import replace

import pytest

from agent import gamedata, observe
from agent.bridge import FIELD_ERROR, GameError, PLAYER_MUT
from agent.memory import Memory
from agent.strategy import events, operations, plan, qing, trade
from agent.strategy.config import profile
from pipeline_support import world
from test_qing import forecast


GD = gamedata.get()
CONCEDE = "我们不能得罪\x16\x16大不列颠。"
RESIST = "我们得做点什么！"


def crisis(text=CONCEDE):
    return dict(id=512, key="opium_wars.1", title="鸦片危机", options=[
        dict(option=0, enabled=True, text=RESIST, default=True),
        dict(option=1, enabled=True, text=text, desc="激进派增加，统一减 1")])


def opening(**changes):
    # As in qing-v4 and qing-full, an ample reserve and ready regulars did
    # not make resistance peaceful. Avoid coupling the choice to military PMs.
    s = forecast(**{**dict(army_size=485, fragile_unity=5, opium_unresolved=True,
                           opium_target=False, opium_conceded=False), **changes})
    units = [dict(name="A", tag="CHI", regular=225, has_commander=True),
             dict(name="B", tag="CHI", regular=260, has_commander=True)]
    return world(s, wars=(), plays=(), formations=units)


@pytest.mark.parametrize("setting", ["avoid", "guarded", "continue_resistance", None])
@pytest.mark.parametrize("urgent", [True, False])
def test_legacy_strength_rules_never_start_the_resistance_branch(monkeypatch, setting, urgent):
    w = replace(opening(), events=[crisis()])
    monkeypatch.setitem(profile(w), "opium_war", setting)
    monkeypatch.setitem(profile(w)["opium"], "minimum_regular", 1)
    monkeypatch.setitem(profile(w)["opium"], "reserve_weeks", 1)
    p = plan.prepare(GD, w, Memory(), urgent=urgent)
    choice, = p.approved
    assert p.interrupt == "event"
    assert choice.kind == "event" and choice.args == {"event_id": 512, "option": 1}
    assert "让步" in choice.decision.why and "统一减 1" in choice.decision.why
    assert "7300" in choice.decision.why and "50%" in choice.decision.why


def test_concession_follows_localized_text_not_position_or_default():
    w = opening()
    ev = crisis("We cannot risk the ire of Great Britain.")
    ev["options"].reverse()
    ev["options"][0]["option"] = 9
    assert events.pick(ev, "CHI", w) == 9
    assert events.pick(ev, snap=w) == 9
    assert events.pick(crisis("我们不能得罪法国。"), "CHI", w) == 1
    assert events.pick(crisis(), "CHI", opening(fragile_unity=2)) == 1


@pytest.mark.parametrize("points", [1, 0, -1, None, True, 1.9, float("nan"), float("inf")])
def test_no_guessed_concession_or_resistance_when_unity_is_at_risk(points):
    w = opening(fragile_unity=points)
    assert not qing.opium_choices(w, profile(w), points)
    assert events.pick(crisis(), "CHI", w, points) is None


def test_joint_observation_conflict_blocks_event_but_missing_getter_can_use_journal():
    entry = dict(key="je_warlord_china", progress_value="1")
    w = replace(opening(), journal={"journal_entries": [entry]}, events=[crisis()])
    p = plan.prepare(GD, w, Memory(), urgent=True)
    assert p.interrupt == "event" and not p.approved
    assert "停止推进" in p.rejected[0].candidate.decision.why
    entry["progress_value"] = "5"
    w = replace(opening(fragile_unity=None), journal={"journal_entries": [entry]})
    assert events.pick(crisis(), "CHI", w) == 1
    assert events.pick(crisis(), "CHI", w, 1) is None


def test_never_fall_back_to_defiance_when_concession_is_missing_or_ambiguous():
    w = opening()
    ev = crisis()
    safe = ev["options"][1]
    for change in (dict(enabled=False), dict(text="不能确认选项"), dict(text="我们不能得罪。"),
                   dict(desc="宣告破产"), dict(option=0), dict(option=None)):
        altered = dict(ev, options=[ev["options"][0], {**safe, **change}])
        assert events.pick(altered, "CHI", w) is None
    ev["options"].append(dict(safe, option=2))
    assert events.pick(ev, "CHI", w) is None
    assert events.pick(crisis(), "CHI", opening(opium_conceded=True)) is None
    assert events.pick(crisis(), "CHI", opening(opium_target=True)) is None


@pytest.mark.parametrize("button", ["禁止鸦片贸易", "解除鸦片禁令", "Ban the Opium Trade"])
def test_resuming_a_resistance_save_does_not_toggle_the_ban_under_peace_policy(button):
    entry = dict(key="je_opium_obsession", buttons=[dict(name=button, possible=True)])
    w = replace(opening(opium_target=True), journal={"journal_entries": [entry]})
    assert not list(operations.journal(w))
    assert not [a for a in plan.prepare(GD, w, Memory()).approved if a.kind == "journal"]


def test_tariff_is_not_proof_of_safety_and_concession_releases_the_economic_planner():
    s = forecast(opium_unresolved=True, fragile_unity=5)
    s.prices["opium"] = dict(price=87.5, base=50, buy=2105.8, sell=970.2)
    s.trade_policies = {"opium": {"Import": "TariffsMax", "Export": "TariffsNone"}}
    assert not trade.candidates(s)
    assert events.pick(crisis(), "CHI", s) == 1
    s.country.update(opium_conceded=True, fragile_unity=4, opium_penalty=True)
    s.trade_policies["opium"]["Import"] = "TariffsLow"
    assert not trade.candidates(s)
    p = plan.prepare(GD, world(s, wars=(), plays=()), Memory())
    assert any(i.kind == "build" for i in p.approved)
    assert not any(i.kind in ("journal", "mobilize", "start_play") for i in p.approved)


class TradeReadings:
    """Only expose the two read-only list lookups available to the helper."""
    goods = f"{PLAYER_MUT}.AccessFirstMarket.GetGoodsSortedByBalance"

    def __init__(self, imports="300", sell="1000", origins=None):
        self.market = [["grain", "5000", "1"], ["opium", sell, imports]]
        self.origins = [["GBR", "7", "300"]] if origins is None else origins
        self.reverse = False

    def rows(self, name, fields, path=None):
        if name == self.goods:
            assert fields == ["Goods.GetKey", "Goods.GetMarketSellOrders|3", "Goods.GetMarketImports|3"]
            return self.market
        assert name == "Goods.GetExportersToMarket" and path == [(self.goods, 1)]
        assert fields == ["Market.GetOwner.GetTagName", "Market.GetOwner.GetRankNumber",
                          "Market.GetExportedAmountToMarket(Goods.GetMarket, Goods.Self)|3"]
        if self.reverse:
            self.market.reverse()
        if isinstance(self.origins, Exception):
            raise self.origins
        return self.origins


@pytest.mark.parametrize("rank,amount,expected", [
    ("7", "250", False), ("6", "250.001", True), ("5", "300", False)])
def test_threshold_is_strict_and_uses_individual_exporter_share_of_sell_orders(rank, amount, expected):
    source = TradeReadings(imports="500", origins=[
        ["GBR", rank, amount], ["PER", "4", str(500 - float(amount))]])
    data = observe.opium_exposure(source)
    assert data["complete"] and data["above_threshold"] is expected
    assert data["import_share"] == .50 and data["exporters"][0]["share"] == float(amount) / 1000
    assert data["exporters"][0]["tag"] == "GBR"


def test_observed_zero_imports_are_distinct_from_unknown_and_from_zero_sell_orders():
    data = observe.opium_exposure(TradeReadings(imports="0", origins=[]))
    assert data["imports"] == 0 and data["import_share"] == 0
    assert data["complete"] and data["above_threshold"] is False
    data = observe.opium_exposure(TradeReadings(imports=FIELD_ERROR + "unsupported", origins=[]))
    assert data["imports"] is None and data["above_threshold"] is None and not data["complete"]
    data = observe.opium_exposure(TradeReadings(imports="0", sell="0", origins=[]))
    assert data["sell_orders"] == 0 and data["import_share"] is None
    assert data["above_threshold"] is None and not data["complete"]
    data = observe.opium_exposure(TradeReadings(sell="200", imports="300"))
    assert data["above_threshold"] is None and "imports_exceed_sell_orders" in data["unavailable"]


@pytest.mark.parametrize("origins", [
    [], [["GBR", "7", "20"]], [["GBR", "7", FIELD_ERROR + "scope"]],
    [["GBR", "", "300"]], [[None, "7", "300"]], [["GBR"]], GameError("market unavailable")])
def test_unreadable_or_unreconciled_sources_never_signal_clearance(origins):
    data = observe.opium_exposure(TradeReadings(origins=origins))
    assert data["above_threshold"] is None and data["unavailable"] and not data["complete"]
    assert data["imports"] == 300


def test_stale_or_non_unique_goods_row_disables_exposure_calculation():
    source = TradeReadings()
    source.reverse = True
    data = observe.opium_exposure(source)
    assert data["above_threshold"] is None and "opium_row_changed" in data["unavailable"]
    source.market.append(["opium", "1000", "300"])
    data = observe.opium_exposure(source)
    assert data["above_threshold"] is None and "opium_row" in data["unavailable"]
