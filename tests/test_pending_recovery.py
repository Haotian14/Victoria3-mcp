"""Only read back an uncertain write, using an offline game and a temporary session."""
import json
from unittest.mock import Mock

import pytest

from agent import campaign, runner, session
from agent.actions import ActionResult
from agent.bridge import BridgeError, GameError
from agent.campaign import Date, RecoveryRequired
from agent.executor import ExecutionUncertain
from test_recovery import task  # noqa: F401


def uncertain_tax(game, mem, *, weekly=False):
    day = str(game.date)
    mem.last_observed_date = day
    if weekly:
        mem.last_step_date = "1836.1.1"
        mem.last_step_result = {"date": mem.last_step_date, "results": ["monthly"]}
        mem.advance_to = str(game.date.next_month())
        mem.interrupt_in_progress = day
    else:
        mem.step_in_progress = day
    mem.unconfirmed = dict(key="tax", kind="set_tax", args={"level": "Low"}, date=day, tag=game.tag)
    result = ActionResult(False, "tax", status="unknown")
    mem.tally(result, "set_tax")
    return result


def begin(task, *, weekly=False):
    task.start("new", "CHI", Date(1836, 2, 1))
    if weekly:
        task.tools.date = Date(1836, 1, 18)
    uncertain_tax(task.tools, task.sessions.memory, weekly=weekly)
    task.sessions._begin("play")
    return task.sessions.path.read_bytes()


def lost_step(game, memory, note, checkpoint):
    game.decisions.append(str(game.date))
    raise ExecutionUncertain(uncertain_tax(game, memory))


def test_late_actual_postcondition_seals_month_without_second_decision(task, monkeypatch):
    elapsed = []
    monkeypatch.setattr(runner, "step", lost_step)
    monkeypatch.setattr(session.readback, "Clock", session.Clock)
    monkeypatch.setattr(campaign.time, "sleep", elapsed.append)
    monkeypatch.setattr(session.observe, "country", lambda b: (
        "大清", {"tag": b.tag}, "Low" if sum(elapsed) >= sum(campaign.BACKOFF) else "High", None, b.date))
    task.run("new", until=Date(1836, 2, 1))
    assert sum(elapsed) == sum(campaign.BACKOFF)
    assert task.tools.decisions == ["1836.1.1"]
    assert task.tools.actions == ["new", "advise"]
    assert task.data["status"] == "milestone" and task.data["months"] == 1
    assert task.data["reconciled"] == [{"date": "1836.1.1", "item": "tax", "status": "applied"}]
    assert task.data["recoveries"] == 1
    assert task.sessions.control()["memory"]["outcome_counts"]["set_tax"] == {"unknown": 0, "applied": 1}


def test_campaign_cannot_restart_transport_recovery_after_probe_budget(task, monkeypatch):
    read = Mock(side_effect=BridgeError("read timeout"))
    monkeypatch.setattr(runner, "step", lost_step)
    monkeypatch.setattr(session.readback, "confirmed", read)
    with pytest.raises(RecoveryRequired, match="未核验"):
        task.run("new", until=Date(1836, 2, 1))
    assert task.data["status"] == "blocked" and task.data["recoveries"] == 0
    assert task.tools.paused and task.tools.decisions == ["1836.1.1"]
    assert task.sessions.control()["memory"]["unconfirmed"]["key"] == "tax"
    assert read.call_count == 1 + len(campaign.BACKOFF)


def test_missing_snapshot_after_positive_read_does_not_commit_early(task, monkeypatch):
    original = begin(task)
    snapshot = session.observe.snapshot
    calls = []

    def delayed(*args, **kwargs):
        assert task.sessions.path.read_bytes() == original
        calls.append(True)
        if len(calls) == 1:
            raise BridgeError("incomplete postcondition snapshot")
        return snapshot(*args, **kwargs)

    monkeypatch.setattr(session.readback, "confirmed", lambda *_: True)
    monkeypatch.setattr(session.observe, "snapshot", delayed)
    task.resume(automatic=True)
    assert len(calls) == 2 and len(task.data["reconciled"]) == 1
    assert task.sessions.control()["memory"]["outcome_counts"]["set_tax"] == {"unknown": 0, "applied": 1}


@pytest.mark.parametrize("weekly", [True, False])
def test_transient_reads_then_repeated_resume_seal_exactly_once(task, monkeypatch, weekly):
    begin(task, weekly=weekly)
    read = Mock(side_effect=[BridgeError("offline"), TimeoutError(), GameError("busy"), True])
    monkeypatch.setattr(session.readback, "confirmed", read)
    task.resume(automatic=True)
    task.resume()
    state = task.sessions.control()
    assert task.sessions.reconcile_pending(state["id"], state["generation"], state["tag"], task.tools.date) == ""
    assert task.sessions.control() == state and read.call_count == 4
    assert len(task.data["reconciled"]) == task.data["recoveries"] == 1
    memory = state["memory"]
    assert memory["unconfirmed"] is memory["step_in_progress"] is memory["interrupt_in_progress"] is None
    assert memory["outcome_counts"]["set_tax"] == {"unknown": 0, "applied": 1}
    assert memory["advance_to"] == "1836.2.1"
    if weekly:
        assert memory["last_step_result"] == {"date": "1836.1.1", "results": ["monthly"]}
    else:
        assert memory["last_step_result"]["partial"] is True
    task.drive()
    assert task.data["months"] == 1 and task.tools.decisions == []


@pytest.mark.parametrize("failure", [False, BridgeError("missing"), ValueError("bad response"), TimeoutError()])
def test_exhaustion_preserves_the_original_file_without_any_write(task, monkeypatch, failure):
    original = begin(task)
    read = Mock(side_effect=[failure] * (1 + len(campaign.BACKOFF)))
    monkeypatch.setattr(session.readback, "confirmed", read)
    monkeypatch.setattr(task.sessions, "_save", lambda *args: pytest.fail("rewrote unconfirmed session"))
    with pytest.raises(RecoveryRequired, match="未核验"):
        task.resume(automatic=True)
    assert read.call_count == 1 + len(campaign.BACKOFF)
    assert task.sessions.path.read_bytes() == original and task.tools.paused
    assert task.tools.actions == ["new", "advise"] and not task.data.get("reconciled")


@pytest.mark.parametrize("changed", ["pid", "tag", "date", "paused", "session", "args", "key", "batch"])
@pytest.mark.parametrize("during_read", [False, True])
def test_changed_world_or_receipt_cannot_be_adopted(task, monkeypatch, changed, during_read):
    expected = begin(task)

    def change():
        nonlocal expected
        if changed in ("pid", "tag", "date", "paused"):
            setattr(task.tools, changed, dict(pid=11, tag="GBR", date=Date(1836, 1, 2), paused=False)[changed])
            return
        state = task.sessions.control()
        mem = state["memory"]
        if changed == "session":
            state["id"] = "replacement"
        elif changed == "batch":
            mem["interrupt_in_progress"] = mem["step_in_progress"]
        else:
            mem["unconfirmed"][changed] = {"level": "High"} if changed == "args" else "other"
        expected = json.dumps(state).encode()
        task.sessions.path.write_bytes(expected)

    def probe(*args):
        if during_read:
            change()
        return during_read

    read = Mock(side_effect=probe)
    monkeypatch.setattr(session.readback, "confirmed", read)
    if not during_read:
        monkeypatch.setattr(campaign.time, "sleep", lambda _: change())
    with pytest.raises(RecoveryRequired):
        task.resume(automatic=True)
    assert read.call_count == 1
    assert task.sessions.path.read_bytes() == expected
    assert task.tools.actions == ["new", "advise"] and not task.data.get("reconciled")


@pytest.mark.parametrize("when", ["before", "delay", "read"])
@pytest.mark.parametrize("global_stop", [False, True])
def test_stop_during_recovery_preserves_pending(task, monkeypatch, when, global_stop):
    original = begin(task)
    stop = task.logs / "stop-play" if global_stop else task.stop_file
    if when == "before":
        stop.touch()

    def probe(*args):
        if when == "read":
            stop.touch()
            return True
        return False

    sleep = Mock(side_effect=lambda _: stop.touch())
    read = Mock(side_effect=probe)
    monkeypatch.setattr(session.readback, "confirmed", read)
    monkeypatch.setattr(campaign.time, "sleep", sleep)
    with pytest.raises(RecoveryRequired, match="停止请求"):
        task.resume(automatic=True)
    assert sleep.call_count == int(when == "delay")
    assert read.call_count == int(when != "before")
    assert task.sessions.path.read_bytes() == original and stop.exists()


def test_unpaused_interrupted_week_never_sends_a_clock_command(task):
    original = begin(task, weekly=True)
    task.tools.paused = False
    with pytest.raises(RecoveryRequired, match="暂停"):
        task.resume(automatic=True)
    assert not task.tools.paused and task.sessions.path.read_bytes() == original
