"""The journal subcommand must only consume already persisted observations."""
import json

import pytest

from scripts import campaign


@pytest.fixture
def folder(tmp_path, monkeypatch):
    path = tmp_path / "campaigns" / "trial"
    path.mkdir(parents=True)
    monkeypatch.setattr(campaign, "LOGS", tmp_path)
    monkeypatch.setattr(campaign, "latest", lambda: "trial")

    def forbidden(*args, **kwargs):
        pytest.fail("journal must not attach, start a worker, or acquire the game lease")

    for name in ("busy", "writer_lease", "detach", "Campaign", "describe"):
        monkeypatch.setattr(campaign, name, forbidden)
    return path


def row(key="je_test", instance=1):
    return dict(key=key, id=f"{key}#{instance}", instance_id=str(instance), name="测试目标",
                active=True, goal="保持进度", days_left=0, deadline="1841.3.1", next_review="1841.4.1",
                risk="critical", decision="act", reason="检查前置条件", failure_cost=["失去修正"],
                progress=[dict(key="test_score", value=0, target=60, ratio=0, trend="steady")],
                actions=[dict(id=f"act-{instance}", kind="journal", status="approved")],
                gaps=[dict(code="observation", field="test_field", reason="缺少实时观测")])


def review(day, entries, **extra):
    return dict(date=day, entries=entries, complete=True, **extra)


def write_months(folder, *records, tail=b""):
    path = folder / "months.jsonl"
    with path.open("wb") as stream:
        for record in records:
            if isinstance(record, bytes):
                stream.write(record + b"\n")
            else:
                stream.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")
        stream.write(tail)
    return path


def test_journal_reads_last_complete_plan_and_matching_receipts(folder, capsys):
    opening = review("1841.1.1", [row("je_prior")])
    day = "1841.3.1"
    plan = review(day, [row(), row(instance=2), row("je_other"), dict(row(instance=4), active=False)],
                  missing=[dict(key="je_test", id="je_test#9", missing_since=day),
                           dict(key="je_other", id="je_other#7", missing_since=day)])
    partial = dict(date="1841.4.1", complete=False, entries=[], gaps=[
        dict(code="observation", field="journal_entries", reason="本次清单不完整")])
    receipt = dict(date=day, id="act-1", kind="journal", status="applied", detail="已核实")
    path = write_months(folder, dict(journal_review=opening), dict(journal_review=plan, receipts=[
        receipt, dict(receipt, date="1841.3.8"), dict(receipt, kind="unrelated"), dict(receipt, id="other")]),
        dict(journal_review=partial), b"{bad}", tail=b'{"half":"\xe4')
    before = path.read_bytes()
    assert campaign.main(["journal", "--entry", "je_test", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["label"] == "trial" and result["date"] == day and result["complete"]
    assert [r["id"] for r in result["entries"]] == ["je_test#1", "je_test#2"]
    assert result["entries"][0]["actions"][0]["receipts"] == [receipt]
    assert not result["entries"][1]["actions"][0]["receipts"]
    assert result["missing"] == plan["missing"][:1]
    assert result["latest_gaps"] == partial["gaps"] and result["newer_records"] == 1
    assert result["malformed"] == 1 and result["unfinished_tail"]
    assert path.read_bytes() == before and list(folder.iterdir()) == [path]


def test_human_view_distinguishes_decisions_receipts_and_unknowns(folder, capsys):
    first = row()
    first["options"] = [dict(name="示例按钮", possible=True, cost=25, decision="defer", reason="等待核验")]
    first["actions"][0]["result"] = "unknown"
    first["actions"] += [dict(id="blocked", status="rejected", reason="预算不足"),
                         dict(id="sent", status="approved", result="unknown")]
    first["last_action"] = dict(id="before", status="applied", date="1841.2.1")
    second = dict(row(instance=2), days_left=None, deadline=None, progress=[])
    plan = review("1841.3.1", [first, second], gaps=[dict(code="catalog", field="labels", reason="缺少名称")])
    receipt = dict(id="act-1", date="1841.3.1", kind="journal", status="applied", detail="已核实")
    write_months(folder, dict(metrics=dict(journal_review=plan), receipts=[receipt]),
                 dict(journal_review=dict(date="1841.4.1", complete=False, entries=[])))
    assert campaign.main(["journal", "--label", "trial"]) == 0
    text = capsys.readouterr().out
    for expected in ("完整计划 1841.3.1", "活跃实例 2", "未含完整计划", "保持进度", "0 / 60",
                     "剩余 0 天", "截止 未记录", "失去修正", "缺少名称", "缺少实时观测", "复核 1841.4.1",
                     "预算不足", "未见回执", "unknown", "before", "applied", "已核实", "不一致",
                     "示例按钮", "费用 25", "等待核验"):
        assert expected in text


def test_closures_are_bounded_and_do_not_resurrect_old_instances(folder, capsys):
    records = [dict(journal_review=review("1841.1.1", [row()]))]
    for i in range(1, 13):
        date = f"1841.{i}.2"
        case = dict(id=f"je_test#{i}", key="je_test", date=date, outcome="disappeared", reason="未确认结果")
        records.append(dict(journal_review=review(date, [], closed=[case, dict(case, key="je_other")])))
    write_months(folder, *records, records[-1])
    assert campaign.main(["journal", "--entry", "je_test", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["complete"] and result["entries"] == []
    assert [case["id"] for case in result["closed"]] == [f"je_test#{i}" for i in range(12, 2, -1)]
    assert {case["outcome"] for case in result["closed"]} == {"disappeared"}
    assert campaign.main(["journal", "--entry", "je_test"]) == 0
    assert "观测中消失，结果未确认" in capsys.readouterr().out


def test_completed_empty_scan_supersedes_previous_scan_even_on_same_day(folder):
    day = "1841.1.1"
    write_months(folder, dict(journal_review=review(day, [row()])),
                 dict(journal_review=review(day, [])),
                 dict(journal_review=dict(date="1841.2.1", complete=True, entries=[None])))
    report = campaign.journal_report(folder)
    assert report["complete"] and report["date"] == day
    assert not report["entries"] and report["newer_records"] == 1


@pytest.mark.parametrize("data", [None, {"start": "1841.1.1", "metrics": {}},
                                  {"journal_review": {"date": "1841.2.1", "complete": False, "entries": [row()]}}])
def test_old_or_unfinished_campaign_never_invents_a_plan(folder, capsys, data):
    if data:
        write_months(folder, data)
    assert campaign.main(["journal", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["complete"] and result["date"] is None and result["entries"] == result["closed"] == []
    assert campaign.main(["journal"]) == 0
    assert "尚无完整的日志管理计划" in capsys.readouterr().out


def test_rollback_discards_superseded_plan_and_closures(folder):
    future = dict(journal_review=review("1842.1.1", [row()], closed=[dict(id="closed", key="je_old")]))
    write_months(folder, future, dict(start="1841.1.1"))
    report = campaign.journal_report(folder)
    assert report["rollbacks"] == 1 and not report["complete"]
    assert report["closed"] == report["entries"] == []


def test_journal_rejects_write_options_and_path_like_labels(folder):
    with pytest.raises(SystemExit):
        campaign.parser().parse_args(["journal", "--foreground"])
    with pytest.raises(ValueError):
        campaign.main(["journal", "--label", "../trial"])



def test_interim_checks_keep_new_instances_and_receipts_separate_from_full_plan(folder, capsys):
    day = "1841.3.8"
    change = dict(reasons=["新增测试目标"], review=dict(
        date=day, entries=[row(instance=2), row(instance=3), row("je_other")], complete=False,
        closed=[dict(key="je_test", id="je_test#1")]))
    receipt = dict(date=day, id="act-2", kind="journal", status="applied", detail="已核实")
    write_months(folder, dict(journal_review=review("1841.3.1", [row()]), end="1841.4.1",
                              journal_updates=[change, change, dict(review=review("1841.5.2", [row()]))],
                              receipts=[receipt, dict(receipt, date="1841.3.1"), dict(receipt, kind="build")]))
    result = campaign.journal_report(folder, "je_test")
    assert result["complete"] and result["date"] == "1841.3.1"
    assert [r["id"] for r in result["entries"]] == ["je_test#1"]
    assert not result["closed"] and result["malformed"] == 1
    update, = result["weekly_updates"]
    assert update["date"] == day and update["reasons"] == ["新增测试目标"]
    assert [r["id"] for r in update["entries"]] == ["je_test#2", "je_test#3"]
    assert update["entries"][0]["actions"][0]["receipts"] == [receipt]
    assert campaign.main(["journal", "--entry", "je_test"]) == 0
    text = capsys.readouterr().out
    assert "周中复查 1841.3.8" in text and "等待月度核验" in text and "已核实" in text


def test_complete_scan_and_disk_rollback_supersede_interim_evidence(folder, capsys):
    original = dict(journal_review=review("1841.1.1", [row()], closed=[dict(id="old", key="je_old")]),
                    end="1841.2.1", journal_updates=[dict(review=review("1841.1.8", [row(instance=2)]))])
    write_months(folder, original, dict(journal_review=review("1841.2.1", [])))
    assert not campaign.journal_report(folder)["weekly_updates"]
    write_months(folder, original, dict(start="1841.1.1"))
    result = campaign.journal_report(folder)
    assert result["rollbacks"] == 1 and not result["entries"] and not result["closed"]
    assert not result["weekly_updates"]
    write_months(folder, original)
    (folder / "status.json").write_text('{"date":"1841.1.1"}', encoding="utf-8")
    result = campaign.journal_report(folder)
    assert result["ahead_of_status"] and not result["entries"] and not result["closed"]
    assert not result["weekly_updates"] and not result["complete"]
    assert campaign.main(["journal"]) == 0
    assert "等待存档恢复或状态同步" in capsys.readouterr().out



def test_cli_and_audit_ignore_superseded_attempts_and_separate_plan_from_execution(folder):
    from tools.audit_journal import audit_months

    day = "1841.3.1"
    lost = dict(journal_review=review(day, [row("je_lost")], closed=[dict(key="je_old", id="old")]))
    cutoff = write_months(folder, lost).stat().st_size
    one, two = row(), row(instance=2)
    one.update(feasibility="viable")
    two["actions"] = [one["actions"][0], dict(id="refused", kind="build", status="rejected")]
    received = dict(date=day, id="act-1", kind="journal", status="applied")
    current = dict(journal_review=review(day, [one, two]), receipts=[received])
    path = write_months(folder, lost, current, tail=b'{"invalid":"\\')
    status = dict(date=day, restores=[dict(months=[0, cutoff])])
    (folder / "status.json").write_text(json.dumps(status))
    query = campaign.journal_report(folder)
    assert len(query["entries"]) == 2 and not query["closed"] and query["unfinished_tail"]
    audit = audit_months(path)
    assert audit["entry_keys"] == ["je_test"] and not audit["closed"]
    assert audit["instances"] == 2 and audit["analyzed_rows"] == 1 and audit["observed_rows"] == 2
    assert audit["linked_receipts"] == 1 and audit["distinct_actions"] == {"applied": 1}
    assert audit["plan_results"] == {"approved": 1, "rejected": 1}
    assert audit["unfinished_tail"] and not audit["malformed"]
