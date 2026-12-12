"""执行结果必须区分未发送、游戏拒绝和发送后尚未核验。"""

from types import SimpleNamespace

import pytest

from agent import executor, runner, observe
from agent.actions import ActionResult, ActionStatus, Actions
from agent.game import Date
from agent.strategy.config import Decision
from pipeline_support import world, run, live, forced, stub_step
from test_actions import FakeBridge
from test_strategy import _row, _snap


def admission_observations(monkeypatch, snap, group):
    live(monkeypatch, snap)
    if group == 'pm':
        st = observe.StateRow(0, 1, 'one', 100, 0, 100, 100_000, None)
        st.buildings["building_university"] = _row("building_university", 1)
        snap.states = [st]
    if group == 'institution':
        snap.country.update(bureaucracy=5000, institution_level_cost=-1000)
        row = observe.InstitutionRow('education', 0, 0, 5, 0, 0, [1, 2, 3, 4, 5])
        snap.institution_details = {"education":row}
        monkeypatch.setattr(observe, 'institution_details', lambda b: {'education': row})
    if group == 'subsidy':
        state = observe.StateRow(0, 1, 'one', 100, 0, 100, 100_000, None)
        row = _row('building_tooling_workshop', 5)
        row.wages_expense = 100
        state.buildings[row.key] = row
        snap.states = [state]


def test_existing_action_result_constructor_is_compatible_and_serializes_status():
    assert ActionResult(True, "build", "", 1, 2).to_dict() == {
        "ok": True, "status": "applied", "action": "build",
        "detail": "", "before": 1, "after": 2,
    }
    assert ActionResult(False, "build").status == ActionStatus.REJECTED


def test_target_already_reached_has_explicit_noop_status():
    b = FakeBridge({"X.Level": "High"})
    result = Actions(b).command("X.SetHigh", "X.Level", target="High")
    assert result.ok and result.status == ActionStatus.NOOP
    assert b.executed == []


def test_command_sent_without_confirmation_is_unknown_not_rejected():
    b = FakeBridge({"IsValid(X.Toggle)": "1", "X.IsOn": "0"})
    result = Actions(b).command("X.Toggle", "X.IsOn", wait=0)
    assert not result.ok and result.status == ActionStatus.UNKNOWN
    assert len(b.executed) == 1


@pytest.mark.parametrize("blocked", [False, True])
def test_execution_audits_guard_block_and_keeps_runner_hooks(monkeypatch, blocked):
    snap = _snap()
    sent = []
    live(monkeypatch, snap)
    monkeypatch.setattr(runner.budget, "action_block", lambda *args: "cash guard" if blocked else "")

    def apply(a, d, current):
        sent.append(d)
        return ActionResult(True, "set tax", "", "Low", "Medium")

    monkeypatch.setattr(executor, "dispatch", apply)
    mem = runner.Memory()
    mem.outcome_counts = {}
    results = run(snap, [Decision("set_tax", {"level": "Medium"})], mem)
    assert len(results) == 1
    expected = "blocked" if blocked else "applied"
    assert results[0].status.value == expected
    assert mem.outcome_counts == {"set_tax": {expected: 1}}
    assert len(sent) == (0 if blocked else 1)
    assert mem.counts == ({} if blocked else {"set_tax": [1, 0]})


def test_result_audit_keeps_rejections_separate_from_controller_blocks():
    results = []
    mem = runner.Memory()
    executor.record_outcome(mem, "build", ActionResult(False, "build", status="blocked"), results)
    executor.record_outcome(mem, "build", ActionResult(False, "build"), results)
    assert mem.outcome_counts == {"build": {"blocked": 1, "rejected": 1}}
    assert mem.counts == {"build": [0, 1]}
    assert len(results) == 2


def test_noop_accounting_uses_status_even_with_unrelated_display_text():
    mem = runner.Memory()
    mem.tally(ActionResult(True, "tax", "Already selected", status="noop"), "set_tax")
    assert mem.counts == {"set_tax": [0, 0]}
    assert mem.outcome_counts == {"set_tax": {"noop": 1}}


def test_dispatch_keeps_snapshot_and_optional_pm_acceptance():
    snap, called = _snap(), []
    a = SimpleNamespace(set_pm=lambda *args: called.append(args) or ActionResult(True, "pm"))
    decision = Decision("set_pm", {"state": 42, "building": "building_logging_camp",
                                   "pm": "pm_saw_mills", "acceptable": ["pm_saw_mills"]})
    assert executor.dispatch(a, decision, snap).ok
    assert called == [(42, "building_logging_camp", "pm_saw_mills", snap, ["pm_saw_mills"])]
    with pytest.raises(ValueError):
        executor.dispatch(a, Decision("missing"), snap)


def test_unknown_first_build_stops_batch_and_play_keeps_reconciliation_marker(monkeypatch):
    snap, sent, advanced, checkpoints = _snap(), [], [], []
    stub_step(monkeypatch, snap)
    state = observe.StateRow(0, 1, "one", 100, 10, 10, 10000, 0)
    for key in ("building_logging_camp", "building_tooling_workshop"):
        state.buildings[key] = _row(key)
    snap.states = [state]
    snap.country.update(money=10_000_000)
    live(monkeypatch, snap)
    decisions = [Decision("build", {"state": 1, "building": key})
                 for key in ("building_logging_camp", "building_tooling_workshop")]
    monkeypatch.setattr(runner, "advise", lambda *args: (world(snap), forced(snap, decisions)))

    def apply(a, d, current):
        sent.append(d.args["building"])
        return ActionResult(False, "build sent", "not confirmed", status="unknown")

    class FakeClock:
        def __init__(self, bridge): pass
        def pause(self): pass
        def date(self): return snap.date
        def run_until(self, target, on_tick=None):
            advanced.append(target)
            return target

    monkeypatch.setattr(executor, "dispatch", apply)
    monkeypatch.setattr(runner, "Clock", FakeClock)
    monkeypatch.setattr(runner, "_record", lambda summary: None)
    mem = runner.Memory()
    with pytest.raises(executor.ExecutionUncertain) as exc:
        runner.step(None, mem)
    assert exc.value.result.status == ActionStatus.UNKNOWN
    assert sent == ["building_logging_camp"]
    assert mem.step_in_progress == "1836.1.1" and mem.last_step_result is None
    assert mem.outcome_counts == {"build": {"unknown": 1}}

    sent.clear()
    mem = runner.Memory()
    report = runner.play(SimpleNamespace(read=lambda expression: "CHI"), 1, mem=mem,
                         checkpoint=lambda value: checkpoints.append(value.step_in_progress))
    assert sent == ["building_logging_camp"] and advanced == []
    assert mem.step_in_progress == "1836.1.1" and mem.last_step_result is None
    assert checkpoints[-1] == "1836.1.1"
    assert report["action_outcomes"] == {"build": {"unknown": 1}}
    assert "ExecutionUncertain" in report["stopped"] and report["months"] == 0


@pytest.mark.parametrize("group,decision", [
    ("institution", Decision("set_institution", {"institution": "education", "level": 1})),
    ("pm", Decision("set_pm", {"state": 1, "building": "building_university", "pm": "pm_philosophy_department"})),
    ("subsidy", Decision("subsidy", {"state": 1, "building": "building_tooling_workshop", "on": True})),
    ("trade", Decision("trade_policy", {"goods": "grain", "side": "Import", "policy": "SubventionsHigh"})),
])
def test_fiscal_block_does_not_apply_game_cooldown_and_recovers_next_date(monkeypatch, group, decision):
    snap = _snap(balance=-100000)
    admission_observations(monkeypatch, snap, group)
    sent = []
    monkeypatch.setattr(executor, "dispatch", lambda a, d, current:
                        sent.append(d) or ActionResult(True, "applied", before=0, after=1))
    mem = runner.Memory()
    results = run(snap, [decision], mem)
    assert len(results) == 1 and results[0].status == ActionStatus.BLOCKED
    assert not sent and mem.blocked == {}
    assert mem.outcome_counts == {decision.kind: {"blocked": 1}}

    snap.date = Date(1836, 1, 2)
    snap.country.update(balance=100_000, money=10_000_000, expenses=100_000)
    results = run(snap, [decision], mem)
    assert sent == [decision] and results[0].status == ActionStatus.APPLIED
    assert mem.outcome_counts == {decision.kind: {"blocked": 1, "applied": 1}}


@pytest.mark.parametrize("group,decision,cooldown_key", [
    ("institution", Decision("set_institution", {"institution": "education", "level": 1}), "institution:education"),
    ("pm", Decision("set_pm", {"state": 1, "building": "building_university", "pm": "pm_philosophy_department"}),
     "pm:1:building_university"),
    ("trade", Decision("trade_policy", {"goods": "grain", "side": "Import", "policy": "SubventionsHigh"}),
     "trade:grain:Import"),
])
def test_actual_game_rejection_still_starts_existing_cooldown(monkeypatch, group, decision, cooldown_key):
    snap = _snap(balance=100_000, money=10_000_000, expenses=100_000)
    admission_observations(monkeypatch, snap, group)
    sent = []
    monkeypatch.setattr(executor, "dispatch", lambda a, d, current:
                        sent.append(d) or ActionResult(False, "game rejected"))
    mem = runner.Memory()
    run(snap, [decision], mem)
    assert mem.blocked[cooldown_key] > snap.date.year * 12 + snap.date.month
    snap.date = Date(1836, 1, 2)
    from agent.strategy.allocation import coordinate
    from agent.gamedata import get
    batch = forced(snap, [decision])
    assert coordinate(get(), world(snap), batch.facts, batch.approved, mem.blocked).rejected[0].code == "cooldown"
    assert sent == [decision]
