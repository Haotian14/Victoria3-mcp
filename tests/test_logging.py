"""Production-method changes are priced across the entire staffed state."""
import pytest

from agent.actions import ActionResult
from agent.game import Date
from agent.gamedata import get
from agent.memory import Memory
from agent.observe import BuildingRow, Snapshot, StateRow, WorldSnapshot
from agent.strategy import production
from agent.strategy.intents import intent

LOGGING = production.LOGGING
SOFT, MIXED, HARD = "pm_no_hardwood", "pm_hardwood", "pm_increased_hardwood"


def camp(sid, levels, method=HARD, employment=1., queued=0, base="pm_saw_mills"):
    state = StateRow(0, sid, f"州{sid}", 100, 20, 100, 500000, None)
    state.buildings[LOGGING] = BuildingRow(LOGGING, [], levels, queued, employment, None, None, True,
                                          current_pms=(base, method))
    return state


def market(*states, wood=(16879.2, 11600.9, 26.82), hardwood=(700, 987.4, 27.68)):
    prices = {good: dict(buy=data[0], sell=data[1], price=data[2], base=cost)
              for good, data, cost in (("wood", wood, 20), ("hardwood", hardwood, 40))}
    return Snapshot(Date(1846, 1, 1), "大清", {"tag": "CHI"}, "Low", None, {}, prices, list(states))


def changes(snapshot, blocked=None):
    world = WorldSnapshot.capture(snapshot, researched={"steelworking"})
    return production.logging_candidates(get(), world, world.researched, blocked=blocked)


def test_large_hardwood_surplus_moves_one_state_to_mixed_mode():
    snapshot = market(camp(1, 25), camp(2, 17))
    decision, = changes(snapshot)
    assert decision.args == dict(state=2, building=LOGGING, pm=MIXED, acceptable=[MIXED])
    assert "+255" in decision.why and "170" in decision.why
    assert snapshot.prices["hardwood"]["sell"] == 987.4
    assert snapshot.states[1].buildings[LOGGING].current_pms[-1] == HARD


def test_use_staffed_levels_and_never_credit_unbuilt_jobs():
    decision, = changes(market(camp(2, 34, employment=.5, queued=5)))
    assert decision.args["pm"] == MIXED
    assert "+255" in decision.why and "170" in decision.why


def test_group_reservation_prevents_second_state_from_spending_same_surplus():
    snapshot = market(camp(1, 10), camp(2, 10), camp(3, 10))
    decision, = changes(snapshot)
    assert decision.args["state"] == 1 and decision.args["pm"] == SOFT
    snapshot.states.reverse()
    assert changes(snapshot) == [decision]


def test_cooldown_uses_the_executor_identity_and_expires_on_due_month():
    snapshot = market(camp(1, 10), camp(2, 9))
    first, = changes(snapshot)
    candidate = intent(get(), snapshot, first, "生产", 35)
    month = snapshot.date.year * 12 + snapshot.date.month
    memory = Memory()
    memory.remember(candidate, ActionResult(True, "pm"), month)
    assert memory.blocked[candidate.key] == month + 24
    assert changes(snapshot, memory.blocked)[0].args["state"] == 2
    snapshot.date = Date(1848, 1, 1)
    assert changes(snapshot, memory.blocked)[0].args["state"] == 1


def test_shortage_reverses_only_if_wood_can_absorb_the_cut():
    snapshot = market(camp(1, 4, SOFT), wood=(300, 800, 8), hardwood=(300, 100, 70))
    assert changes(snapshot)[0].args["pm"] == HARD
    snapshot.prices["wood"]["sell"] = 330
    assert not changes(snapshot)


def test_simple_forestry_cannot_select_high_hardwood():
    snapshot = market(camp(1, 4, SOFT, base="pm_simple_forestry"), wood=(300, 800, 8), hardwood=(300, 100, 70))
    assert changes(snapshot)[0].args["pm"] == MIXED


@pytest.mark.parametrize("bad", [None, 0, -.1, 1.1, False, float("nan")])
def test_unknown_or_invalid_staffing_stops_switch(bad):
    assert not changes(market(camp(1, 10, employment=bad)))


@pytest.mark.parametrize("key,value", [("price", None), ("sell", -2), ("buy", float("inf"))])
def test_incomplete_orders_do_not_authorize_changes(key, value):
    snapshot = market(camp(1, 10))
    snapshot.prices["hardwood"][key] = value
    assert not changes(snapshot)


def test_old_logging_configuration_falls_back_to_new_limits(monkeypatch):
    old = dict(softwood_pm=SOFT, hardwood_pm=HARD, hardwood_states=3, min_hardwood_states=1,
               max_hardwood_states=6, hardwood_price_ratio=1.8, max_per_month=1)
    monkeypatch.setattr(production, "profile", lambda _: {"logging": old})
    snapshot = market(camp(1, 1), camp(2, 1))
    assert len(changes(snapshot)) == 1
    old["hardwood_buffer"] = .5
    assert not changes(snapshot)


def test_post_switch_prices_prevent_a_nominally_profitable_oversized_batch(monkeypatch):
    # 18 levels at current prices would clear the margin, but the resulting
    # increase in hardwood price puts the incremental gain below 12 percent.
    snapshot = market(camp(1, 18))
    assert 15 * 26.82 > 1.12 * 10 * 27.68
    assert not changes(snapshot)
    spec = dict(softwood_pm=SOFT, hardwood_pm=HARD, switch_margin=0)
    monkeypatch.setattr(production, "profile", lambda _: {"logging": spec})
    assert changes(snapshot)[0].args["pm"] == MIXED


def test_sufficient_supply_and_small_surpluses_do_not_reverse_a_recent_change():
    assert not changes(market(camp(1, 1), hardwood=(700, 760, 38)))
    assert not changes(market(camp(1, 1), wood=(1000, 1200, 17)))
    assert not changes(market(camp(1, 1, SOFT), wood=(1000, 1200, 17), hardwood=(700, 710, 39)))


def test_rebalance_only_in_the_direction_of_current_orders():
    snapshot = market(camp(1, 4, SOFT), camp(2, 4, SOFT), camp(3, 4, HARD),
                      wood=(200, 800, 10), hardwood=(120, 20, 70))
    # The first switch adds 80. Even the intermediate method on a second
    # 4-level camp would exceed the 132-unit upper bound.
    decision, = changes(snapshot)
    assert decision.args["state"] == 1 and decision.args["pm"] == HARD


def test_only_identified_connected_sites_can_change():
    snapshot = market(camp(1, 10), camp(2, 10), camp(3, 10))
    snapshot.states[0].isolated = True
    snapshot.states[1].buildings[LOGGING].current_pms = ()
    snapshot.states[2].buildings[LOGGING].current_pms = (SOFT, HARD)
    assert not changes(snapshot)


def test_generic_profit_scan_cannot_drop_a_required_sawmill():
    snapshot = market(camp(1, 10))
    snapshot.prices["tools"] = dict(buy=50, sell=50, price=300, base=40)
    assert not production.candidates(get(), snapshot, {"steelworking"})
    snapshot.states[0].buildings[LOGGING].current_pms = ("pm_saw_mills", SOFT)
    assert production.candidates(get(), snapshot, {"steelworking"})[0].args["pm"] == "pm_simple_forestry"


def test_planner_passes_cooldown_before_reserving_the_hardwood_supply():
    from agent.strategy.plan import prepare

    s = market(camp(1, 10), camp(2, 9))
    s.country.update(money=18_000_000, income=487_000, expenses=463_000, balance=24_000,
                     construction=226, construction_used=226, government_construction_used=74.29,
                     private_construction_used=151.70, construction_goods=230_000,
                     government_construction_goods=77_000, queue_government=0, legitimacy=100)
    s.government_queue = []
    world = WorldSnapshot.capture(s, researched={"steelworking"}, journal={"journal_entries": []})
    memory = Memory(blocked={f"pm:1:{LOGGING}": 1846 * 12 + 5})
    approved = prepare(get(), world, memory).approved
    assert [item.key for item in approved if item.kind == "set_pm"] == [f"pm:2:{LOGGING}"]
