"""Defense is conditional on a real threat, usable strength and readable order results."""
from types import SimpleNamespace

import pytest

from agent import executor, gamedata
from agent.actions import ActionResult, ActionStatus
from agent.strategy import defense, operations
from pipeline_support import world
from test_qing import forecast

PLAY = dict(name="threat", targeted=True, target_tag="CHI", opponent_mobilized=120)
WAR = dict(name="war", index=0, support=20, negotiable=True, leader=True, no_losses=True, settlement_clear=True,
           peace_offered=True, white_peace=True, must_ratify=True, accepted=False, proposer="GBR")
LAND = dict(index=0, war="war", state="福建", invader="GBR", targeted=True, ended=False,
            defenders=[], eligible=["one"])


def unit(name="one", **changes):
    base = dict(index=0, name=name, tag="CHI", regular=30, mobilized=False, mobilizing=False,
                can_mobilize=True, can_demobilize=False, conscripts=15, raised=False, can_raise=False)
    return dict(base, **changes)


def mobilized(name="one", **changes):
    return unit(name, mobilized=True, can_mobilize=False, **changes)


def setting(**extra):
    s = forecast(army_size=485, military_wages=30000, military_goods=4000)
    return world(s, **dict(dict(wars=[], plays=[], formations=[unit()]), **extra))


def choices(w):
    return [d.kind for d in defense.responses(w)]


@pytest.mark.parametrize("play", [
    dict(targeted=False, target_tag="CHI"), dict(targeted=False, target_tag="PRU"), {}, dict(target_tag="GBR")
])
def test_no_mobilization_for_third_party_or_uncertain_play(play):
    w = setting(plays=[play])
    assert not w.threatened and not choices(w)


def test_direct_threat_stops_cuts_and_mobilizes_in_waves():
    w = setting(plays=[PLAY], formations=[unit(str(n), regular=n) for n in range(20, 80, 10)])
    batch = list(defense.responses(w))
    assert [d.args["units"] for d in batch] == [70, 60]
    assert all(d.args["weekly"] > 0 for d in batch)
    assert not {d.kind for d in operations.military(w)} & {"disband", "recruit", "conscripts"}
    w = setting(plays=[PLAY], formations=[unit(mobilizing=True), mobilized("two"), unit("ally", tag="FRA")])
    assert not choices(w)


def test_repeated_names_and_unreadable_flags_do_not_authorize_actions():
    for rows in ([unit(), unit()], [unit(mobilized=None)], [unit(can_mobilize=False)]):
        assert not choices(setting(plays=[PLAY], formations=rows))


def test_peace_demobilizes_and_invasion_uses_only_an_unassigned_ready_formation():
    assert choices(setting(formations=[mobilized(can_demobilize=True)])) == ["demobilize"]
    w = setting(wars=[dict(WAR, no_losses=None)], invasions=[LAND, dict(LAND, state="广东")],
                formations=[mobilized()])
    actions = list(defense.responses(w))
    assert len(actions) == 1 and actions[0].kind == "defend_invasion"
    assert actions[0].args == dict(war="war", state="福建", invader="GBR", name="one")
    for change in (dict(defenders=None), dict(defenders=["two"]), dict(ended=True), dict(targeted=False)):
        w = setting(wars=[dict(WAR, no_losses=None)], invasions=[dict(LAND, **change)], formations=[mobilized()])
        assert "defend_invasion" not in choices(w)


def test_accept_only_verifiable_incoming_white_peace():
    spec = defense.config(setting())
    assert defense.peace_command(WAR, "CHI", spec) == "accept"
    for change in [dict(no_losses=None), dict(no_losses=False), dict(white_peace=False),
                   dict(accepted=True), dict(accepted=None), dict(proposer="CHI"), dict(proposer=""),
                   dict(name="太平天国起义"), dict(negotiable=False), dict(must_ratify=False)]:
        assert defense.peace_command(dict(WAR, **change), "CHI", spec) is None
    offer = dict(WAR, peace_offered=False, white_draft=False, would_white=True)
    assert defense.peace_command(offer, "CHI", spec) == "SetWhitePeace"
    assert not defense.peace_command(dict(offer, white_draft=True), "CHI", spec)
    assert defense.peace_command(dict(offer, white_draft=True, would_accept=True), "CHI", spec) == "ProposePeaceDeal"


def test_white_peace_rejected_if_readback_shows_new_cost_or_own_proposal():
    w = setting(wars=[WAR])
    action = next(d for d in defense.responses(w) if d.kind == "white_peace")
    for current in (dict(WAR, no_losses=False), dict(WAR, proposer="CHI"), dict(WAR, proposer="USA")):
        adapter = SimpleNamespace(wars=lambda: [current], plays=lambda: [])
        assert executor.defend(adapter, action, w).status == ActionStatus.BLOCKED


def test_urgent_policy_prices_mobilization_but_never_uses_debt():
    from agent.strategy import plan
    from agent.memory import Memory
    w = setting(plays=[PLAY])
    p = plan.prepare(gamedata.get(), w, Memory(), urgent=True)
    assert [i.kind for i in p.approved] == ["mobilize"]
    assert p.approved[0].cost.weekly > 0
    w = world(forecast(money=600000), plays=[PLAY], wars=[], formations=[unit()])
    p = plan.prepare(gamedata.get(), w, Memory(), urgent=True)
    assert not [i for i in p.approved if i.kind == "mobilize"]


def test_invasion_dispatch_relocates_changed_indices():
    w = setting(wars=[WAR], formations=[mobilized()], invasions=[LAND])
    act = next(d for d in defense.responses(w) if d.kind == "defend_invasion")
    sent = []
    adapter = SimpleNamespace(wars=lambda: [dict(WAR, index=5)], plays=lambda: [],
                              formations=lambda: [mobilized(index=8)],
                              invasions=lambda index: [dict(LAND, index=9)] if index == 5 else [],
                              invasion_action=lambda *a: sent.append(a) or ActionResult(True, "defend"))
    assert executor.defend(adapter, act, w).ok
    assert sent == [(5, 9, "DeployArmyToDefend", 8)]
    adapter.invasions = lambda index: [dict(LAND, defenders=["other"])]
    assert executor.defend(adapter, act, w).status == ActionStatus.BLOCKED
    assert len(sent) == 1


def test_commanders_do_not_receive_a_duplicate_pending_order():
    commander = dict(name="C", formation="one", choices={"防御前线": 1}, current="推进前线", pending="")
    def decisions(cmd):
        return choices(setting(wars=[WAR], plays=[PLAY], formations=[mobilized()], commanders=[cmd]))
    assert "commander_order" in decisions(commander)
    assert "commander_order" not in decisions(dict(commander, pending="防御前线"))
    assert "commander_order" not in decisions(dict(commander, current="防御前线"))


def test_upgrade_full_formation_only_with_enough_new_equipment():
    s = forecast()
    rows = [dict(name="one", type="非正规步兵", group="infantry", expected_regular=30, regular=30,
                 can_upgrade=True, upgrading=False)]
    def modernization(*techs):
        return list(defense.modernization(world(s, wars=[], plays=[], army=rows, researched=techs)))
    s.prices["small_arms"] = dict(price=60, sell=50, buy=40)
    assert not modernization("line_infantry")
    s.prices["small_arms"]["sell"] = 100
    d, = modernization("line_infantry")
    assert d.args["inputs"] == {"small_arms": 30}
    assert not modernization("line_infantry", "general_staff")
    s.prices["ammunition"] = dict(price=40, sell=100, buy=50)
    d, = modernization("line_infantry", "general_staff")
    assert d.args["inputs"] == {"small_arms": 60, "ammunition": 30}
    for flag in (True, None):
        rows[0]["upgrading"] = flag
        assert not modernization("line_infantry")


def test_treaty_review_checks_each_article_and_the_actual_beneficiary():
    from agent.strategy.diplomacy import accept_proposal
    s = setting()
    treaty = dict(kind="treaty", name="保证独立与建立大使馆")
    good = dict(kind="guarantee_independence", source="FRA", target="CHI")
    assert accept_proposal(dict(treaty, articles=[good, dict(good, kind="offer_embassy")]), s)
    for terms in (None, [], [good, dict(good, kind="foreign_investment_rights")],
                  [dict(good, kind=None)], [dict(good, target="USA")],
                  [dict(good, source="CHI", target="FRA")]):
        assert not accept_proposal(dict(treaty, articles=terms), s)


def test_weekly_war_without_new_orders_uses_lightweight_monitor(monkeypatch):
    from agent import runner, observe
    s = forecast(conflict=True)
    monkeypatch.setattr(observe, "country", lambda b: (s.name, s.country, s.tax_level, None, s.date))
    monkeypatch.setattr(runner.Actions, "events", lambda self: [])
    monkeypatch.setattr(runner.perception, "conflict_readings", lambda a: dict(
        wars=[dict(WAR, peace_offered=False)], plays=[], formations=[mobilized()]))
    monkeypatch.setattr(runner.perception, "capture", lambda *a, **kw: pytest.fail("full scan"))
    audits = []
    monkeypatch.setattr(runner, "record_fiscal", lambda w, m, cb, cadence: audits.append(w.wars[0]["name"]))
    runner.monitor(None, runner.Memory(), print)
    assert audits == ["war"]


def test_fortification_directly_responds_to_invasion_and_inputs():
    from agent.strategy import construction
    from pipeline_support import prepare
    from test_strategy import _row
    s = forecast(construction=150, construction_used=150, government_construction_used=150)
    coast = s.states[0]
    fort = construction.FORT
    coast.name = "广东东部"
    coast.buildings[fort] = _row(fort)
    s.prices["small_arms"] = dict(price=60, sell=60, buy=50)
    invasion = dict(LAND, state="广东东部", naval=True)
    def jobs(i):
        p = prepare(s, wars=[WAR], invasions=[i])
        return [a.args["state"] for a in p.approved if a.kind=="build" and a.args["building"]==fort]
    assert jobs(invasion) == [coast.id]
    for change in (dict(targeted=False), dict(ended=True), dict(state="广西"), dict(naval=False)):
        assert not jobs(dict(invasion, **change))
    coast.buildings[fort].queued = 5
    assert not jobs(invasion)
    coast.buildings[fort].queued = 0
    s.prices["small_arms"]["sell"] = 0
    assert not jobs(invasion)


@pytest.mark.parametrize("ports,rights,executed,clear", [
    (None, [], False, False),
    ([dict(owner="GBR", state="广东东部", name="香港")], [], False, False),
    ([], [dict(source="CHI", target="GBR")], False, False),
    ([], [], True, False),
    ([], [], False, True),
])
def test_white_peace_rechecks_actual_concessions_not_just_the_war_flag(ports, rights, executed, clear):
    from agent.actions import Actions
    class Fake:
        def read(self, *args):
            return "CHI"
        def rows(self, lst, fields, **kwargs):
            if lst == "War.GetAttackersWarGoals":
                return [["香港条约港", "CHI", str(int(executed)), "0"]]
            return []
    actor = Actions(Fake())
    actor.investment_rights = lambda: rights
    actor.treaty_ports = lambda tag: ports
    war = dict(WAR, settlement_clear=False, attackers=[dict(tag="GBR", negotiator=True)],
               defenders=[dict(tag="CHI", negotiator=True)])
    actor._inspect_settlement(war)
    assert war["settlement_clear"] is clear
    assert (defense.peace_command(war, "CHI", defense.config(setting())) == "accept") is clear


def test_reinforce_a_weak_landing_without_redeploying_the_same_unit():
    w = setting(wars=[WAR], formations=[mobilized("one", general="one"), mobilized("two", general="two")],
                invasions=[dict(LAND, defenders=["two"], assigned=["two"], attacking_units=100)])
    order = next(d for d in defense.responses(w) if d.kind=="defend_invasion")
    assert order.args["name"] == "one" and order.args["roster"] == ["two"]


def test_upgrade_switch_uses_actual_in_progress_marker_and_never_cancels():
    from agent.coverage import Coverage
    class Fake:
        count = 0
        def read(self, field, path):
            return "1" if field.startswith("[IsValid") else "非正规步兵"
        def rows(self, lst, fields, path):
            return [["非正规步兵", "1" if self.count else "0"]]
        def exec(self, stmt, path):
            self.count += 1
    a = Coverage(Fake())
    assert a.unit_entry_action(1, 0, "UpgradeRegular").status == ActionStatus.APPLIED
    assert a.unit_entry_action(1, 0, "UpgradeRegular").status == ActionStatus.NOOP
    assert a.b.count == 1


@pytest.mark.parametrize("change", ["none", "wrong", "committed", "backing", "stale", "unknown", "accept"])
def test_sway_icon_retained_requires_neutrality_and_disabled_buttons(change):
    from agent.strategy.diplomacy import declined_sway
    request = dict(kind="sway", name="尝试拉拢", actor="霹雳", accept=change=="accept")
    offer = dict(request, can_accept=False, can_decline=change=="stale")
    play = dict(initiator="大不列颠", target="other" if change=="wrong" else "霹雳",
                supports_initiator=False, supports_target=change=="backing", committed=change=="committed")
    if change=="unknown":
        offer["can_accept"] = None
    assert declined_sway(request, [offer], [play]) is (change == "none")
