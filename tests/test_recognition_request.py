"""Tie an inward embassy order to its active journal, cost, and durable result."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent import executor, readback
from agent.actions import ActionResult
from agent.memory import Memory
from agent.strategy import plan
from test_journal_manager import RECOGNITION, GD, game, recognition_state


def situation(**extra):
    s = recognition_state()
    s.journal_keys = {RECOGNITION}
    s.country["conflict"] = False
    row = dict(key=RECOGNITION, instance_id="502", active=True,
               bars=[dict(name="赢得认可", value="0", max="200")])
    start = dict(partner_ranks={"AUS": 7, "GBR": 7, "USA": 6},
                 partner_relations={"AUS": 50, "GBR": 59, "USA": 95}, embassy_count=0, embassy_requests=())
    return game(row, dto=s, **{**start, **extra})


def run(w, m=None):
    p = plan.prepare(GD, w, m or Memory())
    return p, [d for d in p.approved if d.kind == "request_embassy"]


def test_recognition_order_and_pending_status_are_distinct_from_success():
    w = situation()
    p, offers = run(w)
    offer, = offers
    assert offer.args == dict(partner="GBR", days=1825, instance="502")
    assert not offer.cost.weekly and "treaty" in offer.conflicts
    row, = p.ledger["journal"]["entries"]
    assert row["recognition"]["net_monthly"] == 0
    assert any(a["id"] == offer.key and a["status"] == "approved" for a in row["actions"])
    record = dict(status="pending", target="CHI", partner="GBR")
    assert not run(replace(w, embassy_requests=[record]))[1]
    active = replace(w, embassy_count=1, embassy_requests=[dict(record, status="active")])
    p, offers = run(active)
    assert [o.args["partner"] for o in offers] == ["AUS"]
    assert p.ledger["journal"]["entries"][0]["recognition"]["net_monthly"] == 1


@pytest.mark.parametrize("changes", [
    dict(wars=[dict(name="war")]), dict(wars=None), dict(plays=None),
    dict(embassy_requests=None), dict(embassy_count=None), dict(embassy_count=1),
    dict(embassy_requests=[dict(status="frozen", target="CHI", partner="GBR")]),
    dict(partner_relations={"GBR": 49, "USA": 95}), dict(partner_ranks={"GBR": 6, "AUS": 5}),
    dict(complete=False), dict(proposals=[dict(kind="treaty", name="免费使馆")]),
])
def test_no_embassy_draft_on_partial_or_unsafe_evidence(changes):
    _, offers = run(situation(**changes))
    assert not offers


def test_country_rotation_and_source_specific_cooldown():
    w = situation()
    m = Memory()
    p, (request,) = run(w, m)
    month = p.facts.month
    m.remember(request, ActionResult(False, "对方未同意", status="rejected"), month)
    assert not run(w, m)[1]
    later = replace(w, date=replace(w.date, month=7))
    assert [o.args["partner"] for o in run(later, m)[1]] == ["AUS"]
    m.remember(request, ActionResult(True, "已核验待处理条约"), month)
    assert m.blocked[request.key] == month + 120


@pytest.mark.parametrize("rel,instance,ok", [(59, "502", True), (49, "502", False), (50, "503", False)])
def test_preflight_requires_current_instance_and_relation(monkeypatch, rel, instance, ok):
    w = situation()
    _, (item,) = run(w)
    b = SimpleNamespace(read=lambda *args: str(rel))
    a = SimpleNamespace(b=b, country_ref=lambda tag: "country", embassy_count=lambda tag: 0,
                        journal_index=lambda: [dict(key=RECOGNITION, instance_id=instance)])
    monkeypatch.setattr(executor.observe, "country", lambda _: ("Qing", w.country, None, None, w.date))
    def propose(self, partner, max_weekly, approve, binding_days):
        assert partner == "GBR" and max_weekly == 0 and binding_days == 1825
        assert not approve(1)
        return approve(0)
    monkeypatch.setattr(executor.EmbassyRequests, "propose", propose)
    assert executor.send(a, item, w, None) is ok
    receipt = readback.evidence(item, w)
    monkeypatch.setattr(readback.Clock, "paused", lambda self: True)
    monkeypatch.setattr(readback.EmbassyRequests, "verify", lambda *args: None)
    assert not readback.confirmed(a, receipt)
    monkeypatch.setattr(readback.EmbassyRequests, "verify", lambda *args: dict(target=w.country["tag"]))
    assert readback.confirmed(a, receipt)
