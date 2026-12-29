"""Measure persistent unmet financing demand independently of the strategy policy."""
import json
from dataclasses import replace

import pytest

from agent.telemetry import expansion_review
from agent.strategy.allocation import Candidate, Cost, ExecutionPlan, Rejection
from agent.strategy.config import Decision
from scripts.campaign_report import expansion_audit


def monthly(n=16):
    return [dict(date=f"{1900 + i//12}.{i%12 + 1}.1", cadence="monthly", construction=100,
                 construction_used=99, government_construction_used=5, private_construction_used=94,
                 investment_income=100, investment_pool=6000) for i in range(n)]


def test_backlog_uses_live_share_and_complete_rolling_years():
    rows = monthly()
    a = expansion_audit(rows + [dict(rows[-1], cadence="weekly", investment_income=10_000)], [])
    assert a["samples"] == 16 and a["point_utilization"] == .99
    assert a["private_share"] == pytest.approx(94/99)
    assert a["measured_windows"] == a["backlog_months"] == a["longest_backlog_months"] == 4
    assert a["first_backlog"] == "1901.1.1" and a["last_backlog"] == "1901.4.1"
    assert a["decision_samples"] == 0 and a["last_sector_change"] is None
    json.dumps(a, allow_nan=False)


@pytest.mark.parametrize("key,val", [("construction", 103), ("investment_pool", 1000),
                                      ("investment_income", 0), ("investment_income", None)])
def test_expanding_thin_or_unpriced_funds_cannot_prove_a_plateau(key, val):
    rows = monthly()
    for i, row in enumerate(rows):
        if i >= 12 or key == "investment_income":
            row[key] = val
    assert expansion_audit(rows, [])["backlog_months"] == 0


def test_idle_months_and_gaps_do_not_contribute_false_streaks():
    rows = monthly(42)
    for i in range(1, 5):
        rows[i].update(construction_used=20, private_construction_used=15)
    del rows[19]
    audit = expansion_audit(rows + [rows[-1]], [])
    assert audit["samples"] == 41 and audit["months_below_80pct"] == 4
    assert audit["measured_windows"] == 17 and audit["longest_backlog_months"] == 10


def test_policy_admission_is_separate_from_an_executed_order():
    d = Decision("build", {"building": "building_construction_sector", "state": 1})
    item = Candidate("b", "建造", d, 200, "1900.1.1", Cost(points=25))
    plan = ExecutionPlan(approved=[item], rejected=[
        Rejection(replace(item, key="b:2"), "supply", "铁料有限"),
        Rejection(replace(item, decision=Decision("build", {"building": "building_iron_mine"})), "queue", "已满")])
    audit = expansion_review(plan)
    assert audit == dict(approved=["b"], rejected={"build/supply": 1}, first_reason="铁料有限")
    receipt = dict(kind="build", status="blocked", date="1900.1.1", args=d.args)
    record = dict(start="1900.1.1", construction={"expansion": audit}, receipts=[receipt])
    result = expansion_audit(monthly(), [record])
    assert result["sector_receipts"] == {} and result["decision_samples"] == 1
    assert result["rejected_candidates"] == {"build/supply": 1}
    receipt["status"] = "applied"
    assert expansion_audit(monthly(), [record])["last_sector_change"] == "1900.1.1"
