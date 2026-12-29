"""Offline opening audits distinguish the journal outcome from the terms of peace."""
import json

import pytest

from scripts.campaign_report import opium_audit, print_opium, report


def audit(*, wars=None, actions=(), log=(), progress=None, before=None, after=None):
    opening = dict(date="1836.1.1", cadence="monthly", **(before or {}))
    if wars is not None:
        opening["wars"] = wars
    if progress is not None:
        opening["journal_progress"] = {"je_opium_obsession": progress}
    end = dict(date="1836.2.1", **(after or {}))
    run = dict(start=opening["date"], receipts=actions, log=log, metrics=end)
    return opium_audit(opening, end, [opening], [run])


def event(key, status="applied", day="1836.1.27"):
    return dict(date=day, kind="event", status=status, action=f"事件 {key}")


def test_unobserved_is_distinct_from_not_triggered_and_from_concession():
    assert audit()["outcome"] == "unknown"
    assert audit()["war"]["loss_status"] == "unknown"
    assert audit(after={"opium_conceded": False})["outcome"] == "unknown"
    clear = dict(opium_conceded=False, opium_target=False, lost_opium_wars=False, opium_penalty=False)
    assert audit(before=clear, after=clear)["outcome"] == "not_triggered"
    old = audit(log=["✓ 事件 opium_wars.1「鸦片危机」选「我们不能得罪大不列颠。」"])
    assert old["outcome"] == "conceded" and old["actions"][0]["source"] == "log"
    assert audit(after=dict(opium_conceded=True))["outcome"] == "conceded"


def test_ban_action_is_separate_from_resistance_and_victory():
    response = event("opium_wars.1「鸦片危机」选「We have to do something!」")
    pending = audit(actions=[response])
    assert pending["outcome"] == "resisting" and pending["ban_progress"] is None
    assert [r["code"] for r in pending["actions"]] == ["opium_wars.1.a"]
    button = dict(kind="journal", status="applied", args=dict(entry="je_opium_obsession", button="禁止鸦片贸易"))
    progress = dict(progress_value="60", goal_total="60", timeout_days="15")
    result = audit(actions=[response, button], progress=progress, after=dict(opium_target=False, opium_penalty=False))
    assert result["outcome"] == "resisting"
    assert result["ban_progress"]["value"] == "60"
    assert [r["code"] for r in result["actions"]] == ["opium_wars.1.a", "ban"]
    assert audit(actions=[response, event("opium_wars.3")])["outcome"] == "victory"


def test_inconclusive_or_contradictory_evidence_never_counts_as_a_win():
    for actions in ([event("opium_wars.3", "unknown")], [event("opium_wars.30")],
                    [event("opium_wars.3"), event("opium_wars.4")]):
        assert audit(actions=actions)["outcome"] == "unknown"
    assert audit(log=["候选事件 opium_wars.3", "✗ 事件 opium_wars.3"])["outcome"] == "unknown"
    assert audit(log=["✓ 事件 other.1「提示」可能触发 opium_wars.3"])["outcome"] == "unknown"
    assert audit(actions=[event("opium_wars.3", day="1836.2.3")])["outcome"] == "unknown"
    assert audit(after={"lost_opium_wars": True, "opium_penalty": False})["outcome"] == "defeat"


def test_white_peace_followed_by_defeat_retains_both_dated_receipts():
    accept = dict(kind="white_peace", status="applied", date="1836.1.17", args={"command": "accept"})
    war = dict(name="大不列颠-大清战争", peace_offered=True, white_peace=True, no_losses=True)
    pending = audit(wars=[war], actions=[accept], before=dict(opium_target=True), after=dict(conflict=False))
    assert pending["outcome"] == "resisting" and pending["war"]["loss_status"] == "unknown"
    result = audit(wars=[war], actions=[accept, event("opium_wars.4")], log=["✓ 事件 opium_wars.4"])
    assert result["outcome"] == "defeat" and result["war"]["british_months"] == 1
    assert [r["date"] for r in result["actions"]] == ["1836.1.17", "1836.1.27"]
    assert result["warnings"]


def test_occupation_timer_and_ordinary_split_survive_clear_current_goals():
    region = dict(owner="GBR", name="不列颠广东东部", state="广东东部", region="483", is_port=False)
    goal = dict(name="强制执行条约港", target="CHI", holder="GBR", executed=True, timer=True)
    war = dict(no_losses=True, hostile_port=False, settlement_clear=False, enforced_by_timer=True,
               shared_regions=[region], timer_goals=[goal], executed_against_player=[],
               attackers=[{"tag": "GBR"}], defenders=[{"tag": "CHI"}])
    result = audit(wars=[war], before=dict(opium_target=True))
    assert result["outcome"] == "resisting"
    assert result["war"]["loss_status"] == "confirmed"
    assert result["war"]["loss_evidence"] == [dict(date="1836.1.1", source="timer_goals",
                                                    name=goal["name"], holder="GBR", target="CHI")]
    assert result["war"]["shared_regions"] == [dict(region, date="1836.1.1")]
    war["timer_goals"] = [dict(goal, target="TIB")]
    assert audit(wars=[war])["war"]["loss_status"] == "uncertain"


def test_weekly_port_is_not_erased_when_a_later_month_shows_an_ordinary_split():
    opening = dict(date="1838.6.1", cadence="monthly", wars=[], opium_target=True)
    weekly = dict(date="1838.6.22", cadence="weekly", wars=[dict(
        name="大不列颠-大清战争", enforced_by_timer=True, no_losses=True,
        treaty_ports={"GBR": [dict(state="广东东部", region="483", name="香港")]})])
    later = dict(date="1838.7.1", cadence="monthly", wars=[dict(
        name="大不列颠-大清战争", confirmed_loss=True, hostile_port=False,
        shared_regions=[dict(owner="GBR", name="不列颠广东东部", region="483", is_port=False)])])
    end = dict(date="1838.8.1")
    result = opium_audit(opening, end, [opening, weekly, later], [])
    assert result["war"]["loss_status"] == "confirmed"
    assert result["war"]["british_months"] == 1 and result["war"]["observed_months"] == 2
    assert [(s["date"], s["name"], s["is_port"]) for s in result["war"]["shared_regions"]] == [
        ("1838.6.22", "香港", True), ("1838.7.1", "不列颠广东东部", False)]


def test_missing_month_suppresses_pretrigger_and_territory_inference():
    clear = dict(opium_target=False, opium_conceded=False, lost_opium_wars=False, opium_penalty=False)
    opening = dict(date="1836.1.1", cadence="monthly", wars=[], **clear)
    result = opium_audit(opening, dict(date="1836.3.1", **clear), [opening], [])
    assert result["outcome"] == result["war"]["loss_status"] == "unknown"
    assert "月初战争观测不全" in result["warnings"]


@pytest.mark.parametrize("war", [
    dict(confirmed_loss=True), dict(no_losses=False), dict(executed_against_player=[dict(name="割地")]),
    dict(goals=[dict(target="CHI", executed=True)]), dict(timer_goals=[dict(target="CHI", timer=True)])])
def test_loss_is_independent_of_the_journal_outcome(war):
    result = audit(wars=[war], actions=[event("opium_wars.3")])
    assert result["outcome"] == "victory" and result["war"]["loss_status"] == "confirmed"


def test_allied_britain_and_another_countrys_timer_do_not_become_british_war_or_qing_loss():
    war = dict(name="British war", attackers=[{"tag": "CHI"}, {"tag": "GBR"}], defenders=[{"tag": "FRA"}],
               enforced_by_timer=True, settlement_clear=True, timer_goals=[dict(target="FRA", executed=True)])
    result = audit(wars=[war])
    assert result["war"]["war_months"] == 1 and result["war"]["british_months"] == 0
    assert not result["war"]["loss_evidence"]


def test_date_window_does_not_leak_later_victory_or_repeat_months(tmp_path, capsys):
    folder = tmp_path / "campaigns" / "test"
    folder.mkdir(parents=True)
    (folder / "status.json").write_text('{"first":"1836.1.1", "tag":"CHI"}', encoding="utf-8")
    a, b, c = "1836.1.1", "1836.2.1", "1836.3.1"
    months = [dict(start=a, end=b, metrics=dict(date=b, income=300, investment_income=70, opium_target=True)),
              dict(start=b, end=c, metrics=dict(date=c), receipts=[event("opium_wars.3", day=b)])]
    monthly = dict(date=a, label="test", cadence="monthly", construction_used=44, wars=["大不列颠-大清战争"])
    fiscal = [monthly, monthly, dict(monthly, date=b, construction_used=90, wars=[dict(confirmed_loss=True)])]
    for path, rows in ((folder / "months.jsonl", months), (tmp_path / "fiscal.jsonl", fiscal)):
        path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows) + b'{"unfinished":"\xe4')
    assert "opium" not in report("test", 1, tmp_path)
    result = report("test", 1, tmp_path, opium=True)
    item = result["opium"]
    assert item["outcome"] == "resisting" and item["war"]["loss_status"] == "unknown"
    assert item["war"]["british_months"] == item["war"]["observed_months"] == 1
    assert item["income_excluding_investment"] == 230 and item["avg_construction_used"] == 44
    print_opium([result])
    text = capsys.readouterr().out
    assert "抵抗" in text and "事件胜利" not in text
    final = report("test", 60, tmp_path, opium=True)
    assert not final["window_complete"] and final["opium"]["outcome"] == "victory"
    assert final["opium"]["war"]["loss_status"] == "confirmed"
