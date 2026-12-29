"""Operational responses to the fiscal and social pressures seen in the long campaign."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent import executor, readback
from agent.actions import Actions
from agent.strategy import events, operations
from agent.strategy.config import Decision
from agent.strategy.facts import derive
from pipeline_support import world, live, forced
from test_growth import GD, plateau
from test_living_standards import scene, selected, CLOTHES
from test_qing import forecast


def test_tax_loss_under_positive_bureaucracy_does_not_block_household_response_forever():
    s, prior = scene(CLOTHES)
    assert selected(s, prior, tax_waste=.0459) == [CLOTHES]
    assert not selected(s, prior, tax_waste=.0459, pending_bureaucracy=180)
    assert not selected(s, prior, tax_waste=.052)
    s.country["balance"] = -100
    assert not selected(s, prior, tax_waste=.0459)
    s.country.update(balance=35000, bureaucracy=-100)
    assert not selected(s, prior, tax_waste=.0459)


@pytest.mark.parametrize("flow,cost,expected", [(95000, 175000, 0), (-3000, 175000, 0),
                                                 (95000, 47000, 0), (-3000, 47000, 2)])
def test_army_is_not_discharged_to_cover_a_temporary_construction_bill(flow, cost, expected):
    s = plateau(balance=-79000, money=9350000, expenses=470000, construction_goods=cost,
                investment_income=10000, government_construction_goods=cost-10000)
    row = dict(name="A", type="regular", group="infantry", regular=535, expected_regular=535,
               expected_conscripts=0)
    w = world(s, wars=[], army=[row])
    base = derive(GD, w)
    f = replace(base, funding=replace(base.funding, public_flow=flow))
    assert not f.treasury.emergency
    cuts = [d for d in operations.military(w, f) if d.kind == "disband"]
    assert len(cuts) == expected


@pytest.mark.parametrize("number,label", [(1, "工厂主必须为这些死者负责！"),
                                          (2, "They shall not have dyed in vain!"),
                                          (4, "在残骸清理干净前，关闭酿酒厂。"),
                                          (5, "不应该剥削工人，强迫他们在这种条件下工作。"),
                                          (6, "这种对劳苦大众的骇人虐待不能再继续了！")])
def test_industrial_accident_matches_real_options_without_using_their_order(number, label):
    s = forecast()
    default = dict(option=2, enabled=True, default=True, text="默认", desc="")
    preferred = dict(option=7, enabled=True, text=label, desc="")
    event = dict(key=f"industrial_accident_events.{number}", options=[default, preferred])
    assert events.pick(event, "CHI", s) == 7
    assert "，" in events.event_reason(s, event, 7)
    event["options"].reverse()
    assert events.pick(event, "CHI", s) == 7
    preferred["enabled"] = False
    assert events.pick(event, "CHI", s) == 2
    default["enabled"] = False
    assert events.pick(event, "CHI", s) is None


def test_molasses_disaster_protects_food_supply_during_famine():
    s = forecast()
    event = dict(key="industrial_accident_events.4", options=[
        dict(option=4, enabled=True, default=True, text="关闭酿酒厂"),
        dict(option=9, enabled=True, text="不能让一起悲剧阻挡进步！")])
    assert events.pick(event, "CHI", s) == 4
    s.states[0].famine = True
    assert events.pick(event, "CHI", s) == 9


@pytest.mark.parametrize("mismatch", ["none", "authority", "still_active", "other_lost", "wrong_state", "stale"])
def test_lost_repeal_receipt_needs_released_authority_and_same_state(monkeypatch, mismatch):
    s = forecast(authority=-15.5)
    s.states[0].decrees = ("促进社会流动", "道路养护")
    live(monkeypatch, s)
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    monkeypatch.setattr(Actions, "_decrees", lambda self, path: list(s.states[0].decrees))
    d = Decision("remove_decree", dict(state=1, decree="促进社会流动"))
    item, = forced(s, [d]).approved
    assert not item.cost.authority
    frozen = world(s)
    if mismatch == "stale":
        s.states[0].famine = True
        with pytest.raises(ValueError, match="州或法令情况"):
            executor.refresh(None, frozen, item)
        return
    current, _ = executor.refresh(None, frozen, item)
    record = readback.evidence(item, current)
    if mismatch != "authority":
        s.country["authority"] = 64.5
    if mismatch != "still_active":
        s.states[0].decrees = () if mismatch == "other_lost" else ("道路养护",)
    a = SimpleNamespace(b=object(), _decrees=lambda path: s.states[0].decrees,
                        _state_path=lambda sid: None if mismatch == "wrong_state" else ["path"])
    assert readback.confirmed(a, record) is (mismatch == "none")
