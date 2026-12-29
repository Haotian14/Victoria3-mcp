import json

import pytest

from scripts.campaign_report import report


def attempt(start, end, reason="已走满 1 个月"):
    return dict(start=start, end=end, stopped=reason, seconds=4, metrics=dict(
        date=end, construction=90, construction_used=80, government_construction_used=60,
        private_construction_used=20, money=300, investment_pool=500))


def write_logs(tmp_path, runs, fiscal, **status):
    folder = tmp_path / "campaigns" / "qing-growth"
    folder.mkdir(parents=True)
    state = dict(first="1841.1.1", **status)
    (folder / "status.json").write_text(json.dumps(state), encoding="utf-8")
    for path, rows in ((folder / "months.jsonl", runs), (tmp_path / "fiscal.jsonl", fiscal)):
        with path.open("wb") as out:
            for row in rows:
                out.write(json.dumps(dict(row, label="qing-growth")).encode() + b"\n")
            out.write(b'{"unfinished":"\xe4')
    return folder


def sample(date, cadence="monthly", **values):
    return dict(date=date, cadence=cadence, **values)


@pytest.mark.parametrize("repeat", [True, False])
def test_interruption_and_recovery_are_distinct_from_sampling(tmp_path, repeat):
    a, b, c = "1841.1.1", "1841.2.2", "1841.3.1"
    rows = [attempt(a, a, "未核验"), attempt(a, b), attempt(b, c), attempt(c, c, "下一阶段")]
    fiscal = [sample(a, "final"), sample(a, construction=75), sample(a, "final", money=-1)]
    if repeat:
        fiscal.append(sample(a, construction=76))
    fiscal += [sample(b, "final"), sample(b), sample(c, "final"), sample(c), sample(c, "final", money=-5)]
    write_logs(tmp_path, rows, fiscal, reconciled=[{"date": a}, {"date": c}])
    r = report("qing-growth", 2, tmp_path, 1841)
    assert r["window_complete"] and r["months"] == r["monthly_records"] == r["completed_months"] == 2
    assert r["interruptions"] == ["未核验"] and r["same_month_resumptions"] == [a]
    assert r["repeated_observations"] == int(repeat)
    assert r["minimum_cash"] == -1 and r["reconciled"] == [{"date": a}]
    assert r["construction_history"][0]["capacity"] == r["start"]["construction"] == 75
    assert r["construction_history"][-1]["growth"] == 15
    assert r["end"]["investment_pool"] == 500 and r["attempts"] == 3
    json.dumps(r, allow_nan=False)


def test_live_short_window_uses_only_completed_endpoint(tmp_path):
    a, b = "1841.1.1", "1841.2.1"
    write_logs(tmp_path, [attempt(a, b), attempt(b, b, "暂停")], [sample(a), sample(b), sample(b, "weekly")])
    r = report("qing-growth", 60, tmp_path, 1841)
    assert not r["window_complete"] and r["completed_months"] == r["monthly_records"] == 1
    assert r["interruptions"] == ["暂停"] and not r["same_month_resumptions"]
    assert r["construction_history"][-1]["sectors"] is None


def test_old_sparse_logs_do_not_shift_opening_or_claim_coverage(tmp_path):
    a, b, c, d = "1841.1.1", "1841.2.1", "1841.3.1", "1841.4.1"
    write_logs(tmp_path, [attempt(a, b), attempt(c, d)], [sample(c)])
    r = report("qing-growth", 3, tmp_path, 1841)
    assert r["start"]["date"] == a and r["start"]["construction"] is None
    assert not r["window_complete"] and r["discontinuities"] == [c]
    assert (r["months"], r["completed_months"], r["monthly_records"]) == (3, 2, 1)
    assert r["missing_monthly_samples"] == 2


def test_pending_first_month_does_not_count_as_progress(tmp_path):
    a = "1841.1.1"
    write_logs(tmp_path, [], [sample(a, construction=77), sample("1841.1.7", "weekly", construction=79)])
    r = report("qing-growth", 60, tmp_path, 1841)
    assert r["start"]["construction"] == 77
    assert r["months"] == r["completed_months"] == r["monthly_records"] == 0
    assert not r["growth"] and not r["window_complete"]


def test_jump_to_target_is_not_a_verified_month(tmp_path):
    a, c = "1841.1.1", "1841.3.1"
    write_logs(tmp_path, [attempt(a, c)], [sample(a)])
    r = report("qing-growth", 2, tmp_path, 1841)
    assert r["months"] == 2 and r["completed_months"] == 0
    assert r["discontinuities"] == [a] and not r["window_complete"]


def test_sixty_month_sample_and_snapshot_audit(tmp_path):
    dates = [f"{1841 + n // 12}.{n % 12 + 1}.1" for n in range(62)]
    rows, fiscal = [], []
    for i, (start, end) in enumerate(zip(dates, dates[1:])):
        if i == 8:
            rows.append(attempt(start, start, "中断"))
            fiscal.append(sample(start, balance=-500))
        rows.append(attempt(start, end))
        fiscal.append(sample(start, balance=100, construction=90, construction_used=80,
                             government_construction_used=60, private_construction_used=18 if i == 10 else 19.99))
        fiscal.append(sample(end, "final"))
    folder = write_logs(tmp_path, rows, fiscal)
    year = folder / "year-1846.json"
    snap = dict(date=dates[60], states=[dict(buildings=[dict(building="building_construction_sector", levels=n)])
                                      for n in (2, 3)])
    year.write_text(json.dumps(snap), encoding="utf-8")
    r = report("qing-growth", 60, tmp_path, 1841)
    assert r["window_complete"] and r["completed_months"] == r["construction_samples"] == 60
    assert r["repeated_observations"] == 1 and r["same_month_resumptions"] == [dates[8]]
    assert r["allocation_discrepancies"] == [dates[10]]
    history = r["construction_history"]
    assert [row["date"] for row in history] == dates[:61:12]
    assert history[1]["previous_year_samples"] == 12 and history[1]["previous_year_balance"] == 100
    assert history[-1]["sectors"] == 5
    year.write_bytes(b'{"date": "1846.1.')
    assert report("qing-growth", 60, tmp_path, 1841)["construction_history"][-1]["sectors"] is None


@pytest.mark.parametrize("source", ["months", "fiscal", "status"])
def test_rollback_cannot_mix_timelines(tmp_path, source):
    a, b, c = "1841.1.1", "1841.2.1", "1841.3.1"
    runs = [attempt(a, b), attempt(b, c)]
    fiscal = [sample(a), sample(b), sample(c, "final")]
    if source == "months":
        runs.append(attempt(a, b))
    if source == "fiscal":
        fiscal.append(sample(a))
    write_logs(tmp_path, runs, fiscal, date=a if source == "status" else c)
    with pytest.raises(ValueError, match="回退|早于"):
        report("qing-growth", 2, tmp_path, 1841)
