"""Audit old saves using past evidence only. No game or persisted control writes."""
from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from agent import bridge, game, gamedata, replay
from agent.memory import Memory
from agent.strategy import plan
from agent.telemetry import metrics
from pipeline_support import world
from test_private_growth import market, scan
from tools.audit_growth import prior_evidence, report


@pytest.fixture(autouse=True)
def no_game(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("离线回放不得打开任何游戏接口")
    monkeypatch.setattr(bridge.Bridge, "__init__", forbidden)
    monkeypatch.setattr(game, "launch", forbidden)


def observed():
    earlier = scan(market(1), scan(market(0)))
    previous = earlier.history()
    previous.pop("private_history")
    mem = Memory(previous={"date": "1935.11.1", "construction_funding": previous})
    w = world(market(), wars=[], plays=[])
    by_month = {}
    for i in range(4):
        row = metrics(world(market(max(0, i - 2)), wars=[], plays=[]))
        row.update(date=f"1935.{8 + i}.1", label="trial", cadence="monthly", conflict=False, emergency=False)
        if i < 2:
            row["investment_pool"] -= (2 - i) * 3e6
        by_month[1935 * 12 + 8 + i] = row
    return SimpleNamespace(world=w, memory=mem), by_month


def test_no_lookahead_or_changes_to_archived_memory():
    snap, observations = observed()
    before = deepcopy(snap.memory.previous)
    adjusted, note = prior_evidence(snap, observations)
    assert snap.memory.previous == before
    assert "财政记录" in note and adjusted.previous != before
    observations[1935 * 12 + 12] = {"investment_pool": -1000}
    assert prior_evidence(snap, observations)[0].previous == adjusted.previous
    assert prior_evidence(SimpleNamespace(world=snap.world, memory=adjusted), observations)[1] == "原有记忆"


@pytest.mark.parametrize("mode", ["missing", "duplicate", "changed", "war", "emergency", "stale"])
def test_no_reconstruction_with_conflicting_or_partial_history(mode):
    snap, observations = observed()
    k = max(observations)
    if mode == "missing":
        del observations[k - 1]
    elif mode == "duplicate":
        observations[k - 1] = None
    elif mode == "stale":
        observations[k]["date"] = "1935.11.2"
    else:
        observations[k][{"changed": "investment_pool", "war": "conflict", "emergency": "emergency"}[mode]] = True
    result, _ = prior_evidence(snap, observations)
    assert result.previous == snap.memory.previous


def test_hash_checked_report_only_loads_its_own_label(tmp_path):
    snap, observations = observed()
    folder = tmp_path / "campaigns" / "trial"
    folder.mkdir(parents=True)
    status = dict(label=folder.name, date="1936.1.1", tag="CHI")
    (folder / "status.json").write_text(json.dumps(status))
    original = plan.prepare(gamedata.get(), snap.world, snap.memory)
    ref = replay.record(folder, snap.world, snap.memory, original)
    row = dict(start=str(snap.world.date), end=status["date"], replay=ref)
    (folder / "months.jsonl").write_text(json.dumps(row) + "\n", encoding="utf8")
    with (tmp_path / "fiscal.jsonl").open("w", encoding="utf8") as out:
        for observed_row in observations.values():
            out.write(json.dumps(observed_row) + "\n")
            out.write(json.dumps(dict(observed_row, label="other", investment_pool=0)) + "\n")
    result = report("trial", tmp_path)
    assert result["samples"] == 1 and "财政记录" in result["snapshots"][0]["evidence"]
    assert result["totals"]["original"] == result["totals"]["replay"]
    assert result["snapshots"][0]["with_history"]["authorized_private"] > 0
    (folder / ref["file"]).write_bytes(b"damaged")
    with pytest.raises(ValueError, match="SHA-256"):
        report("trial", tmp_path)
