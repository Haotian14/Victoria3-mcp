"""Cross-domain execution boundaries with no game process or network."""
import pytest

from agent import executor, observe, perception
from agent.actions import ActionResult
from agent.bridge import FIELD_ERROR
from agent.memory import Memory
from agent.strategy.allocation import ExecutionPlan
from agent.strategy.config import Decision
from agent.strategy.intents import intent
from agent.telemetry import metrics
from pipeline_support import live, snapshot, world
from test_sector_dispatch import GD, empty_queue, order


@pytest.mark.parametrize("scenario", [
    "unchanged", "missing", "mismatched", "no_demand", "slow_queue", "pm_change", "missing_price", "no_supply",
])
def test_late_expansion_rechecks_private_queue_prices_methods_and_wages(monkeypatch, scenario):
    s, w, f = empty_queue()
    live(monkeypatch, s)
    n = {"no_demand": 68, "slow_queue": 60}.get(scenario, 40)
    jobs = [dict(under_construction=i < n, points=1344 / n if i < n else 0) for i in range(68)]
    if scenario == "missing":
        jobs.clear()
    if scenario == "mismatched":
        jobs[0]["points"] += 20
    method = "pm_wooden_buildings" if scenario == "pm_change" else "pm_iron_frame_buildings"
    prices = {k: dict(v) for k, v in s.prices.items()}
    if scenario == "missing_price":
        del prices["tools"]
    if scenario == "no_supply":
        prices["iron"]["sell"] = 0
    monkeypatch.setattr(executor.Coverage, "construction_queue", lambda self, private=False: jobs if private else [])
    monkeypatch.setattr(executor.Coverage, "_pms", lambda self, path: [method])
    monkeypatch.setattr(executor.observe, "prices", lambda b: prices)
    sent = []
    def record(_, item, live, trial):
        sent.append(item.key)
        return ActionResult(True, item.key)
    monkeypatch.setattr(executor, "send", record)
    proposal = ExecutionPlan(approved=[order(w, 1)], facts=f)
    result, = executor.execute(None, proposal, w, Memory(), lambda _: None)
    assert (result.status.value == "applied") == (scenario == "unchanged")
    assert len(sent) == int(scenario == "unchanged")


def test_queue_summary_excludes_pending_projects_and_keeps_uncertainty():
    s = snapshot(queue_private=2)
    jobs = [dict(under_construction=True, points=34), dict(under_construction=False, points=34)]
    assert metrics(world(s, private_queue=jobs))["private_projects"] == {
        "total": 2, "active": 1, "complete": True, "points": 34}
    assert metrics(world(s, private_queue=jobs[:1]))["private_projects"]["points"] is None
    assert "private_projects" not in metrics(world(s))


def test_party_absent_is_not_the_same_as_unobserved():
    class Fake:
        def rows(self, path, fields):
            rows = [("0", FIELD_ERROR, "0"), ("1", "改革党", "1"), ("1", FIELD_ERROR, "0"), ()]
            return [[f"集团{n}", "0.12", "0", "0", "2", "10", "20", *row] for n, row in enumerate(rows)]
    parties = observe.interest_groups(Fake())
    assert [(g.party, g.insurrectionary) for g in parties] == [
        ("", False), ("改革党", True), (None, False), (None, None)]


@pytest.mark.parametrize("scenario", ["ok", "party", "uprising", "power", "removed", "ruler"])
def test_emergency_cabinet_never_blindly_reuses_a_changed_coalition(monkeypatch, scenario):
    s = snapshot(legitimacy=0, ruler_ig="乙", tag="CHI")
    s.igs = [observe.IGRow(0, "甲", .08, True, False, 4, party="", insurrectionary=False),
             observe.IGRow(1, "乙", .5, False, False, 5, party="", insurrectionary=False)]
    before = world(s)
    live(monkeypatch, s)
    monkeypatch.setattr(observe, "interest_groups", lambda _: s.igs)
    if scenario == "party":
        s.igs[1].party = "新党"
    if scenario == "uprising":
        s.igs[1].insurrectionary = True
    if scenario == "power":
        s.country["legitimacy"] = 80
    if scenario == "ruler":
        s.country["ruler_ig"] = "甲"
    members = ["乙"] if scenario == "removed" else ["甲", "乙"]
    d = Decision("reform_government", dict(names=members, emergency_cabinet=True))
    item = intent(GD, before, d, "改组", 230)
    if scenario == "ok":
        assert executor.refresh(None, before, item)[1].args["members"] == [0, 1]
    else:
        with pytest.raises(ValueError, match="改组前"):
            executor.refresh(None, before, item)


@pytest.mark.parametrize("key,require_journal", [("communism.1", False), ("boxer_rebellion_events.1", True)])
def test_high_impact_events_use_fresh_context_during_interrupts(monkeypatch, key, require_journal):
    s = snapshot(tag="CHI", opium_target=False, subsidies=0)
    live(monkeypatch, s)
    monkeypatch.setattr(observe, "construction_queue", lambda b: [])
    monkeypatch.setattr(observe, "laws", lambda b: {"g": observe.LawRow("g", "law_x", "x", [])})
    monkeypatch.setattr(observe, "interest_groups", lambda b: [observe.IGRow(0, "甲", .5, True, False)])
    monkeypatch.setattr(observe, "institution_details", lambda b: {"教育": observe.InstitutionRow("教育", 1, 0, 2, 0, 1)})
    monkeypatch.setattr(perception.LawCommitments, "records", lambda _: [])
    monkeypatch.setattr(perception.Clock, "date", lambda _: s.date)
    monkeypatch.setattr(perception.Coverage, "events", lambda _: [{"key": key}])
    monkeypatch.setattr(perception.Coverage, "journal", lambda _: {"complete": True})
    monkeypatch.setattr(perception, "conflict_readings", lambda *a, **kw: dict(wars=[], plays=[]))
    observed = perception.capture(None, urgent=True)
    assert observed.laws["g"].key == "law_x" and observed.igs[0].name == "甲"
    assert observed.institution_details["教育"].level == 1
    assert bool(observed.journal) == require_journal



def test_cabinet_final_name_check_catches_index_shift_after_relocation(monkeypatch):
    from agent import actions
    groups = [observe.IGRow(i, name, .22, i == 0, False) for i, name in enumerate(("甲", "丙", "乙"))]
    monkeypatch.setattr(actions, "interest_groups", lambda b: groups)
    actor = actions.Actions(object())  # No reform method. A sent command would fail the test.
    changed = Decision("reform_government", dict(emergency_cabinet=True, members=[0, 1], names=["甲", "乙"]))
    result = executor.dispatch(actor, changed, snapshot())
    assert result.status == actions.ActionStatus.BLOCKED
    assert result.before == result.after == ["甲"]
