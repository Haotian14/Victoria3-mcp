"""Offline disk replays keep original bytes, but expose only the selected timeline."""
import json
import sys

import pytest

from agent import campaign
from agent.campaign import Campaign, Date, active_log_lines, append_jsonl, log_join
from scripts import campaign_report
from scripts.campaign_report import report
from test_campaign import Tools
from test_recovery import task  # noqa: F401  actual persisted session with a fake game


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(campaign.paths, "save_dir", lambda: str(tmp_path))
    monkeypatch.setattr(campaign.gamedata, "validate_installed_version", lambda: None)
    monkeypatch.setattr(campaign.time, "sleep", lambda _: None)
    tools = Tools(tmp_path)
    task = Campaign(tools, "trial", tmp_path)
    play = tools.play

    def observed(months, label):
        row = play(months, label)
        # Distinguish rolled-back fiscal data from the replay.
        cash = -100 if tools.pid == 10 and tools.date > Date(1837, 1, 1) else 550
        row["end_metrics"].update(date=row["end"], money=cash)
        row.update(snapshot_retries=2, endpoint_recovered=True, action_log=[dict(recovered=True)])
        for when, cadence in ((row["start"], "monthly"), (row["end"], "final")):
            append_jsonl(tmp_path / "fiscal.jsonl", dict(label=label, date=when, cadence=cadence, money=cash))
        return row

    tools.play = observed
    tools.after_month = lambda: task.stop_file.touch() if tools.date == Date(1837, 3, 1) else None
    task.run("new", until=Date(1839, 1, 1))
    assert task.data["months"] == 14
    return task


def replay(task, month):
    task.tools.pid = 0
    task.tools.after_month = lambda: task.stop_file.touch() if task.tools.date == Date(1837, month, 1) else None
    task.run("resume")


def test_disk_replay_keeps_raw_logs_and_rewinds_all_branch_counters(recorded):
    task = recorded
    monthly, fiscal = task.folder / "months.jsonl", task.logs / "fiscal.jsonl"
    suffix = dict(date="1837.2.1", item="superseded", status="applied")
    task.update("stopped", reconciled=[suffix])
    append_jsonl(fiscal, dict(label="other", cadence="monthly", date="1850.2.1", money=-888))
    before = monthly.read_bytes(), fiscal.read_bytes()
    replay(task, 4)
    state = campaign.load_json(task.path)
    assert monthly.read_bytes().startswith(before[0]) and fiscal.read_bytes().startswith(before[1])
    assert len(monthly.read_bytes().splitlines()) == 17
    assert len(list(active_log_lines(monthly, state))) == 15
    assert state["months"] == state["outcomes"]["applied"] == 15
    assert state["snapshot_retries"] == 30
    assert state["readback_recoveries"] == state["recovered_endpoints"] == 15
    assert state["reconciled"] == [] and state["restores"][0]["superseded_reconciled"] == [suffix]
    assert state["restores"][0]["previous_counts"]["outcomes"] == {"applied": 14}
    active = report(task.label, 15, task.logs)
    assert active["window_complete"] and active["monthly_records"] == active["completed_months"] == 15
    assert active["minimum_cash"] == 550 and active["outcomes"]["build"]["applied"] == 15
    assert any(json.loads(raw)["label"] == "other" for raw in active_log_lines(fiscal, {}, stream="fiscal"))


def test_two_replays_of_one_checkpoint_use_the_union_of_excluded_ranges(recorded):
    replay(recorded, 4)
    replay(recorded, 5)
    first, second = recorded.data["restores"]
    assert first["months"][0] == second["months"][0] < first["months"][1] < second["months"][1]
    summary = report(recorded.label, 16, recorded.logs)
    assert summary["window_complete"] and not summary["discontinuities"]
    assert summary["attempts"] == summary["monthly_records"] == 16
    assert len(summary["restores"]) == 2 and summary["minimum_cash"] == 550


def test_same_day_interruption_after_checkpoint_is_excluded_even_without_a_date_change(recorded):
    cp = recorded.data["checkpoints"][-1]
    recorded.save_report(dict(start=recorded.data["date"], end=recorded.data["date"], seconds=2,
                              stopped="出错：ExecutionUncertain", action_outcomes={"build": {"unknown": 1}},
                              log_tail=[], end_metrics={"date": recorded.data["date"]}))
    recorded.update("blocked", date=cp["game_date"])
    replay(recorded, 2)
    assert recorded.data["outcomes"] == {"applied": 13}
    assert recorded.data["restores"][0]["previous_counts"]["outcomes"]["unknown"] == 1
    assert not report(recorded.label, 13, recorded.logs)["interruptions"]


def test_verified_overshoot_restore_accepts_only_the_recorded_january_join(task, monkeypatch, capsys):
    task.tools.lost = "new_year"
    task.run("new", until=Date(1837, 1, 1))
    assert task.data["date"] == "1837.1.2"
    task.tools.pid = 0
    task.run("resume", until=Date(1838, 1, 1))
    assert log_join(task.data, "1837.1.2", "1837.1.1")
    assert not log_join(task.data, "1837.1.3", "1837.1.1")
    assert not log_join(task.data, "1838.1.2", "1838.1.1")
    assert report(task.label, 24, task.logs)["window_complete"]
    assert report(task.label, 12, task.logs, from_year=1837)["window_complete"]
    monkeypatch.setattr(campaign_report, "report", lambda label, months, **kw: report(label, months, task.logs, **kw))
    monkeypatch.setattr(sys, "argv", ["campaign_report.py", "--months", "24", "--construction", task.label])
    campaign_report.main()
    text = capsys.readouterr().out
    assert "磁盘恢复" in text and "1837.1.2 → 1837.1.1" in text and "日期断点 0" in text


def test_same_process_resume_does_not_count_as_disk_restore(recorded):
    recorded.tools.after_month = recorded.stop_file.touch
    recorded.run("resume")
    result = report(recorded.label, 15, recorded.logs)
    assert result["window_complete"] and not result["restores"]
    assert [s["mode"] for s in result["sessions"]] == ["new", "resume"]


@pytest.mark.parametrize("fallback", [True, False])
def test_legacy_missing_metrics_use_only_matching_final_reads(tmp_path, fallback):
    folder = tmp_path / "campaigns" / "legacy"
    folder.mkdir(parents=True)
    day, end = "1836.1.1", "1836.2.1"
    campaign.atomic_json(folder / "status.json", dict(first=day, date=end))
    append_jsonl(folder / "months.jsonl", dict(start=day, end=end, stopped="已走满 1 个月"))
    if fallback:
        append_jsonl(tmp_path / "fiscal.jsonl", dict(date=end, cadence="final", label="legacy", gdp=120))
    append_jsonl(tmp_path / "fiscal.jsonl", dict(date=end, cadence="monthly", label="legacy", gdp=999))
    result = report("legacy", 1, tmp_path, opium=True)
    assert result["end"]["gdp"] == (120 if fallback else None)
    assert result["window_complete"] is fallback
    assert result["missing_endpoint_metrics"] == ([] if fallback else [end])


@pytest.mark.parametrize("ambiguous", [False, True])
def test_legacy_restore_requires_unique_log_match_only_for_reporting(recorded, ambiguous):
    cp = recorded.data["checkpoints"][-1]
    for key in ("log_offsets", "log_counts", "live_date"):
        cp.pop(key)
    recorded.update("stopped")
    if ambiguous:
        path = recorded.folder / "months.jsonl"
        append_jsonl(path, json.loads(path.read_bytes().splitlines()[11]))
    replay(recorded, 4)
    assert recorded.data["date"] == "1837.4.1" and recorded.data["status"] == "stopped"
    if ambiguous:
        assert "months" in recorded.data["restores"][0]["log_errors"]
        with pytest.raises(ValueError, match="无法区分"):
            report(recorded.label, 15, recorded.logs)
    else:
        assert recorded.data["outcomes"] == {"applied": 15}
        assert report(recorded.label, 15, recorded.logs)["window_complete"]


def test_appending_after_split_utf8_or_missing_newline_never_glues_two_records(tmp_path):
    path = tmp_path / "months.jsonl"
    prefix = '{"label":"大清"}\r\n'.encode() + b'{"lost":"\xe6'
    path.write_bytes(prefix)
    append_jsonl(path, {"new": "完整"})
    assert path.read_bytes().startswith(prefix + b"\n")
    first, damaged, last = active_log_lines(path)
    assert json.loads(first)["label"] == "大清" and json.loads(last)["new"] == "完整"
    with pytest.raises(ValueError):
        json.loads(damaged)


@pytest.mark.parametrize("span", [[1, 3], [0, 30], [-1, 3], [6, 3]])
def test_bad_offsets_never_truncate_or_hide_valid_history(tmp_path, span):
    path = tmp_path / "months.jsonl"
    original = b"{}\n{}\n"
    path.write_bytes(original)
    with pytest.raises(ValueError, match="区间"):
        list(active_log_lines(path, {"restores": [{"months": span}]}))
    assert path.read_bytes() == original
