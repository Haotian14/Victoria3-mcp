"""Reconcile lost responses using positive evidence only."""
from types import SimpleNamespace
from copy import deepcopy

import pytest

from agent import executor, observe, readback, runner
from agent.actions import ActionResult, ActionStatus
from agent.bridge import BridgeError
from agent.strategy.config import Decision
from pipeline_support import forced, live, snapshot, world
from test_strategy import _row


def building(monkeypatch):
    s = snapshot(money=10000000)
    key = "building_logging_camp"
    st = observe.StateRow(0, 1, "North", 100, 0, 25, 100000, 0)
    st.buildings[key] = _row(key, 1)
    s.states = [st]
    s.government_queue = []
    live(monkeypatch, s)
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    return s, key, st.buildings[key]


@pytest.mark.parametrize("mismatch", ["state", "key", "government", "queued", "level", "tag", "paused", "none"])
def test_build_readback_requires_same_epoch_and_exact_delta(monkeypatch, mismatch):
    s, key, row = building(monkeypatch)
    s.country["tag"] = "CHI"
    d = Decision("build", dict(state=1, building=key))
    record = readback.evidence(forced(s, [d]).approved[0], s)
    queue = dict(state_id=2 if mismatch == "state" else 1, building="wrong" if mismatch == "key" else key)
    s.country["queue_government"] = 2 if mismatch == "government" else 1
    row.queued = 0 if mismatch == "queued" else 1
    if mismatch == "level":
        row.levels += 1
    if mismatch == "tag":
        s.country["tag"] = "GBR"
    if mismatch == "paused":
        monkeypatch.setattr(readback.Clock, "paused", lambda self: False)
    a = SimpleNamespace(b=object(), construction_queue=lambda: [queue])
    assert readback.confirmed(a, record) is (mismatch == "none")


def test_lost_receipt_reads_back_once_and_cannot_duplicate(monkeypatch):
    s, key, row = building(monkeypatch)
    s.country["tag"] = "CHI"
    w = world(s)
    plan = forced(s, [Decision("build", dict(state=1, building=key))])
    attempts = []
    def lose_after_send(a, item, live, ledger):
        attempts.append(item.key)
        s.government_queue.append(dict(state_id=1, building=key))
        s.country["queue_government"] = 1
        # Snapshot rows are read-only in production. Replace the entire DTO so
        # the evidence reflects the original before state, not a shared fixture.
        s.states = deepcopy(s.states)
        s.states[0].buildings[key].queued = 1
        raise BridgeError("response lost")
    monkeypatch.setattr(executor, "send", lose_after_send)
    memory = runner.Memory()
    outcome, = executor.execute(object(), plan, w, memory, lambda _: None)
    assert outcome.status == ActionStatus.APPLIED and memory.action_log[-1]["recovered"]
    assert memory.unconfirmed is None and len(attempts) == 1


def test_readback_does_not_equate_absent_data_with_success(monkeypatch):
    probes = []
    def unavailable(a, item):
        probes.append(item)
        raise BridgeError("offline")
    monkeypatch.setattr(readback, "confirmed", unavailable)
    monkeypatch.setattr(readback.time, "sleep", lambda n: None)
    lost = ActionResult(False, "sent", status="unknown")
    assert readback.verify(None, {"key": "1"}, lost) is lost
    assert len(probes) == 3


@pytest.mark.parametrize("stage,expected", [
    ("assigned", True), ("arrived", True), ("wrong state", False), ("idle", False),
    ("another army", False), ("ambiguous", False), ("not assigned", False)])
def test_defend_invasion_readback_distinguishes_marching_from_arrival(monkeypatch, stage, expected):
    s = snapshot(tag="CHI")
    live(monkeypatch, s)
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    choice = dict(name="直隶绿营", war="战役", state="广东东部", invader="大不列颠")
    record = dict(kind="defend_invasion", tag="CHI", date=str(s.date), args=choice)
    formation = dict(tag="CHI", name="直隶绿营", traveling=stage != "idle", travel_days=10)
    inv = dict(state="福建" if stage == "wrong state" else "广东东部", targeted=True, ended=False,
               invader="大不列颠", assigned=[] if stage=="not assigned" else ["直隶绿营"],
               defenders=["直隶绿营"] if stage=="arrived" else [])
    if stage == "another army":
        formation["name"] = "闽浙绿营"
    if stage == "arrived":
        formation.update(traveling=False, travel_days=0)
    adapter = SimpleNamespace(b=object(), formations=lambda: [formation] * (2 if stage=="ambiguous" else 1),
                              wars=lambda: [dict(index=0, name="战役")], invasions=lambda i: [inv])
    assert readback.confirmed(adapter, record) is expected


@pytest.mark.parametrize("command,change,verified", [
    ("SetWhitePeace", dict(white_draft=True), True),
    ("SetWhitePeace", dict(white_draft=False), False),
    ("ProposePeaceDeal", dict(proposer="CHI"), True),
    ("ProposePeaceDeal", dict(proposer="GBR"), False),
    ("accept", dict(accepted=True), True),
    ("accept", dict(accepted=True, proposer="RUS"), False),
    ("accept", dict(accepted=True, white_peace=False), False),
    ("accept", dict(accepted=False), False),
])
def test_peace_readback_confirms_only_the_same_proposal(monkeypatch, command, change, verified):
    live(monkeypatch, snapshot(tag="CHI"))
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    record = dict(kind="white_peace", tag="CHI", date="1836.1.1",
                  args=dict(war="war", command=command, proposer="GBR"))
    row = dict(name="war", peace_offered=True, white_peace=True, proposer="GBR")
    row.update(change)
    a = SimpleNamespace(b=object(), wars=lambda: [row])
    assert readback.confirmed(a, record) is verified
    a.wars = lambda: []
    assert not readback.confirmed(a, record)
    a.wars = lambda: [row, row]
    assert not readback.confirmed(a, record)
