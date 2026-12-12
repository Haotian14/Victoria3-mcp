"""Session continuity, recovery and writer exclusion without starting the game."""
import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent import runner, session
from agent.game import Date


class World:
    url = "http://127.0.0.1:8766"
    pid = 123
    tag = "CHI"
    date = Date(1836, 1, 1)

    def health(self):
        return {"ok": True, "pid": self.pid, "base": "1000"}


@pytest.fixture
def world(monkeypatch):
    value = World()
    monkeypatch.setattr(session.gamedata, "validate_installed_version", lambda: None)
    monkeypatch.setattr(session.observe, "country",
                        lambda bridge: ("test", {"tag": bridge.tag}, None, None, bridge.date))
    class Clock:
        def __init__(self, bridge):
            self.bridge = bridge
        def pause(self):
            pass
    monkeypatch.setattr(session, "Clock", Clock)
    return value


def install_step(monkeypatch, calls):
    def step(bridge, memory, checkpoint):
        calls.append(bridge.date)
        memory.step_in_progress = str(bridge.date)
        checkpoint(memory)
        memory.law_stall += 1
        memory.blocked["reform"] = bridge.date.year * 12 + bridge.date.month + 6
        result = {"date": str(bridge.date), "metrics": {"date": str(bridge.date)}, "results": []}
        memory.last_step_date = memory.last_observed_date = str(bridge.date)
        memory.last_step_result = result
        memory.step_in_progress = None
        checkpoint(memory)
        return result
    monkeypatch.setattr(runner, "step", step)


def test_step_survives_new_service_and_reuses_same_day(world, tmp_path, monkeypatch):
    calls = []
    install_step(monkeypatch, calls)
    first = session.SessionService(world, tmp_path)
    assert first.step()["reused"] is False
    other = session.SessionService(world, tmp_path)
    receipt = other.step()
    assert receipt["reused"] is True and len(calls) == 1
    receipt["metrics"]["date"] = "changed"
    assert other.step()["metrics"]["date"] == "1836.1.1"
    world.date = Date(1836, 2, 1)
    other.step()
    assert other.memory.law_stall == 2
    assert other.memory.blocked["reform"] == 1836 * 12 + 8


@pytest.mark.parametrize("change", ["country", "process", "backwards"])
def test_identity_change_resets_control_and_world_caches(world, tmp_path, monkeypatch, change):
    install_step(monkeypatch, [])
    world.date = Date(1837, 1, 1)
    service = session.SessionService(world, tmp_path)
    service.step()
    old_id = service.state["id"]
    session.actions._ANSWERED[123] = 1
    session.observe._costs["old"] = 10
    if change == "country":
        world.tag = "PRU"
    elif change == "process":
        world.pid += 1
    else:
        world.date = Date(1836, 1, 1)
    service.step()
    assert service.state["id"] != old_id
    assert service.memory.law_stall == 1
    assert not session.actions._ANSWERED and not session.observe._costs


def test_interrupted_step_is_not_replayed_even_after_restart(world, tmp_path, monkeypatch):
    def fail(bridge, memory, checkpoint):
        memory.step_in_progress = str(bridge.date)
        checkpoint(memory)
        raise RuntimeError("response lost")
    monkeypatch.setattr(runner, "step", fail)
    service = session.SessionService(world, tmp_path)
    with pytest.raises(RuntimeError, match="response lost"):
        service.step()
    restarted = session.SessionService(world, tmp_path)
    with pytest.raises(session.RecoveryRequired, match="未确认完成"):
        restarted.step()
    calls = []
    install_step(monkeypatch, calls)
    restarted.reset()
    restarted.step()
    assert len(calls) == 1


def test_manual_action_invalidates_receipt_and_uses_same_memory(world, tmp_path, monkeypatch):
    calls = []
    install_step(monkeypatch, calls)
    service = session.SessionService(world, tmp_path)
    service.step()
    @service.mutation
    def act():
        return {"ok": True, "status": "applied"}
    act()
    service.step()
    assert len(calls) == 2 and service.memory.law_stall == 2


def test_unknown_manual_result_requires_reconciliation(world, tmp_path, monkeypatch):
    install_step(monkeypatch, [])
    service = session.SessionService(world, tmp_path)
    @service.mutation
    def uncertain():
        return {"ok": False, "status": "unknown"}
    uncertain()
    with pytest.raises(session.RecoveryRequired):
        session.SessionService(world, tmp_path).step()


def test_answered_events_are_shared_across_service_restarts(world, tmp_path, monkeypatch):
    install_step(monkeypatch, [])
    service = session.SessionService(world, tmp_path)
    @service.mutation
    def answer():
        session.actions._ANSWERED[77] = 2
        return {"ok": True}
    answer()
    session.actions._ANSWERED.clear()  # A newly started process has an empty cache.
    restarted = session.SessionService(world, tmp_path)
    restarted.step()
    assert session.actions._ANSWERED == {77: 2}


def test_existing_process_notices_another_services_reset(world, tmp_path, monkeypatch):
    install_step(monkeypatch, [])
    old = session.SessionService(world, tmp_path)
    old.step()
    other = session.SessionService(world, tmp_path)
    other.reset()
    other.step()
    session.observe._costs["stale"] = 10
    session.actions._ANSWERED[12] = 1
    old.step()
    assert old.state["id"] == other.state["id"]
    assert not session.observe._costs and not session.actions._ANSWERED


def test_preview_does_not_commit_planner_memory(world, tmp_path, monkeypatch):
    install_step(monkeypatch, [])
    service = session.SessionService(world, tmp_path)
    service.step()
    def preview(bridge, memory):
        memory.law_stall = 99
        memory.blocked.clear()
        return "snapshot", "plan"
    monkeypatch.setattr(runner, "advise", preview)
    before = service.path.read_bytes()
    assert service.advise() == ("snapshot", "plan")
    assert service.path.read_bytes() == before


def test_play_reuses_control_and_baseline_isolated(world, tmp_path, monkeypatch):
    install_step(monkeypatch, [])
    service = session.SessionService(world, tmp_path)
    service.step()
    def play(bridge, months, *, mem, checkpoint, **kwargs):
        assert mem.law_stall == (1 if kwargs["act"] else 0)
        mem.law_stall += 1
        bridge.date = bridge.date.next_month()
        mem.last_observed_date = str(bridge.date)
        if checkpoint:
            checkpoint(mem)
        return {"stopped": "已走满 1 个月", "end": str(bridge.date)}
    monkeypatch.setattr(runner, "play", play)
    service.play(1)
    assert service.memory.law_stall == 2
    service.play(1, act=False)
    assert service.memory.law_stall == 2
    assert json.loads(service.path.read_text(encoding="utf-8"))["last_date"] == "1836.3.1"


def test_failed_play_remains_incomplete(world, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "play", lambda *a, **k: {"stopped": "出错：BridgeError"})
    service = session.SessionService(world, tmp_path)
    service.play(1)
    with pytest.raises(session.RecoveryRequired):
        service.play(1)


@pytest.mark.parametrize("content", ["{broken", "[]", "null"])
def test_bad_session_file_fails_without_replacing_evidence(world, tmp_path, content):
    service = session.SessionService(world, tmp_path)
    service.path.parent.mkdir(parents=True)
    service.path.write_text(content, encoding="utf-8")
    with pytest.raises(session.RecoveryRequired, match="损坏"):
        service.step()
    assert service.path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("months", [0, -1, 1.5, True, 1201])
def test_bad_duration_rejected_before_accessing_game(tmp_path, months):
    class Offline:
        url = "offline"
        def health(self):
            pytest.fail("must not access game")
    with pytest.raises(ValueError):
        session.SessionService(Offline(), tmp_path).play(months)


def test_writer_is_reentrant_and_excludes_other_threads(tmp_path):
    lock = tmp_path / "play.lock"
    def contender():
        with session.writer_lease(lock):
            return "unexpected"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with session.writer_lease(lock), session.writer_lease(lock):
            with pytest.raises(session.SessionBusy):
                pool.submit(contender).result()
        assert pool.submit(contender).result() == "unexpected"


def test_writer_excludes_other_processes_and_releases(tmp_path):
    lock = tmp_path / "play.lock"
    script = """
import sys
from pathlib import Path
from agent.session import writer_lease, SessionBusy
try:
    with writer_lease(Path(sys.argv[1])):
        pass
except SessionBusy:
    sys.exit(17)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    def run():
        return subprocess.run([sys.executable, "-c", script, str(lock)], env=env,
                              capture_output=True, timeout=15)
    with session.writer_lease(lock):
        blocked = run()
        assert blocked.returncode == 17, blocked.stderr.decode(errors="replace")
    released = run()
    assert released.returncode == 0, released.stderr.decode(errors="replace")


def test_checkpoint_records_latest_date_and_omits_bulk_telemetry(world, tmp_path, monkeypatch):
    install_step(monkeypatch, [])
    service = session.SessionService(world, tmp_path)
    service.step()
    service.memory.last_observed_date = "1836.5.1"
    service.memory.history = [{"date": "1836.1.1"}] * 500
    service._save()
    saved = json.loads(service.path.read_text(encoding="utf-8"))
    assert saved["last_date"] == "1836.5.1" and "history" not in saved["memory"]
    world.date = Date(1836, 4, 1)
    previous_id = saved["id"]
    service.step()
    assert service.state["id"] != previous_id
