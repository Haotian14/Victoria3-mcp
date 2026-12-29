"""Regression cases from qing-peace social mobility and authority readings."""
import json

import pytest

from agent import gamedata
from agent.bridge import FIELD_ERROR, GameError
from agent.game import Date
from agent.memory import Memory
from agent.observe import StateRow
from agent.strategy import decrees
from agent.strategy.config import Decision
from agent.strategy.intents import intent
from pipeline_support import prepare, world
from test_qing import forecast
from test_strategy import _row

MOBILITY = "促进社会流动"
RELIEF = "紧急救济"
ROADS = "道路养护"
GD = gamedata.get()


def country(authority=413., active=8):
    s = forecast(authority=authority)
    # Eight orders in 1836. The last two provinces later overtook incumbents.
    pop = [24213496, 22832408, 20936384, 20092808, 17672008,
           16324832, 15192604, 15046132, 15721391, 15708587]
    codes = (933, 934, 931, 924, 24, 927, 23, 914, 919, 913)
    s.states = [StateRow(i, sid, str(sid), 100, 80, 50, n, 1000,
                         decrees=(MOBILITY,) if i < active else ())
                for i, (sid, n) in enumerate(zip(codes, pop))]
    return s


def advance(s, mem):
    # Persist exactly the previous-month section used by the campaign runner.
    report = decrees.history(world(s), mem)
    mem.previous = {"decrees": json.loads(json.dumps(report, allow_nan=False))}
    s.date = s.date.next_month()


def test_new_top_eight_provinces_do_not_create_two_extra_orders_in_1839():
    s = country()
    assert not decrees.candidates(s)
    s.states[6].incorporated = False
    s.states[7].isolated = True
    assert not decrees.candidates(s)
    s.states[7].decrees = ()
    order, = decrees.candidates(s)
    assert order.args == dict(state=919, decree=MOBILITY)


def test_inventory_checks_every_province_even_without_available_authority():
    s = country(authority=-15.5)
    seen = []
    class Census:
        def _decrees(self, path):
            i = path[0][1]
            seen.append(i)
            return [MOBILITY] if i < 8 else []
    for state in s.states:
        state.decrees = ()
    decrees.inventory(s, Census())
    assert seen == list(range(10))
    action, = decrees.candidates(world(s))
    assert action.kind == "remove_decree" and action.args == dict(state=914, decree=MOBILITY)
    planned = prepare(s)
    item, = [item for item in planned.approved if item.kind == "remove_decree"]
    assert item.cost.authority == 0
    assert not [item for item in planned.approved if item.cost.authority]


def test_no_reading_or_writing_unconfigured_profiles():
    s = country(authority=-1)
    s.country.update(tag="PRU")
    decrees.inventory(s, object())
    assert not decrees.candidates(s)
    assert not decrees.history(s)


@pytest.mark.parametrize("invalid", ["failure", "token", "duplicate", "identity", "missing"])
def test_incomplete_active_roster_neither_adds_nor_removes_orders(invalid):
    s = country(active=10)
    class Census:
        def _decrees(self, path):
            if path[0][1] == 9:
                if invalid == "failure":
                    raise GameError("decree list unavailable")
                if invalid == "token":
                    return [FIELD_ERROR + "missing"]
                if invalid == "duplicate":
                    return [MOBILITY, MOBILITY]
            return [MOBILITY]
    decrees.inventory(s, Census())
    if invalid == "identity":
        s.states[-1].id = s.states[0].id
    if invalid == "missing":
        s.states[-1].decrees = None
    for authority in (-15.5, 413.):
        s.country["authority"] = authority
        assert not decrees.candidates(s)
        assert not decrees.history(s)


def test_cleanup_respects_actual_limits_and_waits_for_a_confirmed_refund():
    s = country(authority=208.25, active=10)
    mem = Memory()
    # Returning the first order should not generate eight new decisions.
    for sid in (914, 23):
        order, = decrees.candidates(s, mem)
        assert order.kind == "remove_decree" and order.args["state"] == sid
        advance(s, mem)
        s.state(sid).decrees = ()
        s.country["authority"] += 80
    assert not decrees.candidates(s, mem)


def test_avoid_reissuing_a_recently_removed_order_on_another_state():
    s = country(authority=-15.5)
    s.date = Date(1848, 11, 1)
    mem = Memory()
    action, = decrees.candidates(s, mem)
    advance(s, mem)
    s.state(action.args["state"]).decrees = ()
    s.country["authority"] = 420
    for _ in range(3):
        assert not decrees.candidates(s, mem)
        advance(s, mem)
    order, = decrees.candidates(s, mem)
    assert order.kind == "set_decree" and order.args["state"] == 919


def test_blocked_province_does_not_strand_a_negative_authority_balance():
    s = country(authority=-15.5)
    mem = Memory()
    first, = decrees.candidates(s, mem)
    action = intent(GD, world(s), first, "法令", 250)
    mem.blocked[action.key] = s.date.year * 12 + s.date.month + 6
    second, = decrees.candidates(s, mem)
    assert second.args["state"] == 23


def test_uncovered_famine_takes_priority_without_borrowing_a_future_refund():
    s = country(authority=49)
    s.states[0].famine = s.states[1].famine = True
    reclaim, = decrees.candidates(s)
    assert reclaim.kind == "remove_decree" and reclaim.args["decree"] == MOBILITY
    s.country["authority"] = 50
    reclaim, relief = decrees.candidates(s)
    assert reclaim.kind == "remove_decree" and relief.kind == "set_decree"
    assert relief.args == dict(state=933, decree=RELIEF)
    assert intent(GD, world(s), relief, "法令", 320).cost.authority == 50
    assert intent(GD, world(s), Decision("set_decree", dict(state=933, decree=ROADS)), "法令", 70).cost.authority == 100
    s.country["authority"] = 100
    assert [d.args["decree"] for d in decrees.candidates(s)] == [RELIEF, RELIEF]


def test_disappearing_famine_alone_does_not_prove_that_relief_is_safe_to_remove():
    s = country(authority=-10, active=0)
    mem = Memory()
    for st in s.states[:4]:
        st.decrees = (RELIEF,)
    s.states[-1].famine = True
    for _ in range(5):
        assert not decrees.candidates(s, mem)
        advance(s, mem)
    # The game's own weekly condition check removed one order.
    s.country["authority"] = 80
    s.states[0].decrees = ()
    action, = decrees.candidates(s, mem)
    assert action.args == dict(state=913, decree=RELIEF)


def test_only_persistent_post_removal_infrastructure_headroom_releases_a_road():
    s = country(authority=-10, active=0)
    st = s.states[0]
    st.decrees, st.infrastructure, st.infrastructure_usage = (ROADS,), 105, 90
    mem = Memory()
    for _ in range(4):
        assert not decrees.candidates(s, mem)
        advance(s, mem)
    st.infrastructure = 150
    assert not decrees.candidates(s, mem)
    assert not decrees.candidates(s, mem)
    advance(s, mem)
    assert not decrees.candidates(s, mem)
    advance(s, mem)
    order, = decrees.candidates(s, mem)
    assert order.kind == "remove_decree" and order.args == dict(state=933, decree=ROADS)


@pytest.mark.parametrize("condition", ["famine", "relief", "queue", "missing", "isolated", "skipped", "unknown"])
def test_temporary_infrastructure_changes_cannot_cause_road_churn(condition):
    s = country(authority=-10, active=0)
    st = s.states[0]
    st.decrees, st.infrastructure = (ROADS,), 200
    mem = Memory()
    advance(s, mem)
    advance(s, mem)
    if condition == "famine":
        st.famine = True
    if condition == "relief":
        st.decrees = (ROADS, RELIEF)
    if condition == "queue":
        row = st.buildings["building_iron_mine"] = _row("building_iron_mine")
        row.queued = 1
    if condition == "missing":
        st.infrastructure_usage = None
    if condition == "isolated":
        st.isolated = True
    if condition == "skipped":
        s.date = s.date.next_month()
    if condition == "unknown":
        s.country["authority"] = None
    assert not decrees.candidates(s, mem)
