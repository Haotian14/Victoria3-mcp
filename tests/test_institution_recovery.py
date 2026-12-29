"""1920.11.1 Qing regression. Idle investment target 0 is a sentinel in 1.15.3."""
from dataclasses import replace

import pytest

from agent import observe, session, readback
from agent.actions import Actions, ActionStatus
from agent.game import Date
from agent.strategy import institutions
from agent.strategy.config import Decision
from pipeline_support import snapshot
from test_session import world  # noqa: F401


IDLE = observe.InstitutionRow("教育", 1, 0, 5, 0., 1., [1], False)
BILL = Decision("set_institution", {"institution": "教育", "level": 1})


@pytest.mark.parametrize("level,target,changing,satisfied", [
    (1, 0, False, True), (1, 0, True, False), (1, 0, None, False),
    (0, 1, True, True), (2, 1, True, True), (2, 1, False, False),
    (None, 1, True, False), (1, None, False, False), (1, 2, True, False), (2, 0, False, False),
])
def test_idle_and_active_changes_use_separate_evidence(level, target, changing, satisfied):
    actual = replace(IDLE, level=level, target=target, changing=changing)
    assert actual.satisfies(1) == satisfied


@pytest.mark.parametrize("level", [1, 2, 3])
def test_school_law_effect_already_meets_service_floor(level):
    s = snapshot(tag="CHI", tax_waste=.04, balance=5665, bureaucracy=542.93, institution_level_cost=-5211)
    s.institutions = ["教育"]
    s.institution_details = {"教育": replace(IDLE, level=level)}
    assert institutions.pending_bureaucracy(s) == 0
    assert not institutions.candidates(s)
    if level == 1:
        assert institutions.action_block(s, BILL)


def test_manual_route_also_reads_idle_status_before_sending(monkeypatch):
    class Fake:
        def rows(self, *args, **kwargs):
            return [["1"]]
        def read(self, expr, path):
            return {"[Institution.GetInvestmentLevel]": "1",
                    "[Institution.GetTargetInvestmentLevel]": "0",
                    "[Institution.IsChangingLevel]": "0"}[expr]
        def exec(self, *args, **kw):
            pytest.fail("should not send a change to the same funded level")
    player = Actions(Fake())
    monkeypatch.setattr(player, "_find", lambda *a, **kw: ([("education", 0)], ["教育"]))
    assert player.set_institution("教育", 1).status == ActionStatus.NOOP


def test_resume_seals_existing_month_only_after_observing_idle_level(world, tmp_path, monkeypatch):
    world.date = Date(1920, 11, 1)
    service = session.SessionService(world, tmp_path)
    mem, date = service._bind()
    mem.step_in_progress = str(date)
    mem.unconfirmed = dict(kind="set_institution", key="institution:教育", args=BILL.args, tag="CHI", date=str(date))
    mem.tally(session.actions.ActionResult(False, "教育", status="unknown"), "set_institution")
    service._begin("play")
    before = service.control()
    data = {"教育": replace(IDLE, changing=True)}
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    monkeypatch.setattr(observe, "institution_details", lambda bridge: data)
    monkeypatch.setattr(observe, "snapshot", lambda *a, **kw: replace(snapshot(tag=world.tag), date=date))
    args = before["id"], before["generation"], "CHI", date
    assert service.reconcile_pending(*args) == ""
    assert service.control() == before
    data["教育"] = IDLE
    assert service.reconcile_pending(*args) == "institution:教育"
    assert service.memory.advance_to == "1920.12.1"
    assert service.memory.unconfirmed is None
    assert service.memory.outcome_counts["set_institution"] == {"unknown": 0, "applied": 1}
    assert service.reconcile_pending(*args) == ""
    assert service.step()["reused"]
