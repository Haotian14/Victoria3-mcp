"""离线核对日志目录、管理器覆盖和战役中的实际处理记录。只读，无需启动游戏。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent import gamedata  # noqa: E402
from agent.campaign import active_log_lines, load_json, valid_label  # noqa: E402
from agent.game import Date  # noqa: E402
from agent.legacy_history import resolve_history  # noqa: E402
from agent.memory import Memory  # noqa: E402
from agent.observe import Snapshot, WorldSnapshot  # noqa: E402
from agent.strategy import journal  # noqa: E402
from agent.strategy.allocation import ExecutionPlan  # noqa: E402
from agent.strategy.facts import derive  # noqa: E402
from agent.strategy.journal_conditions import catalog  # noqa: E402
from agent.strategy.journal_rules import SPECIAL  # noqa: E402


def audit_catalog(entry=None):
    """One synthetic, empty observation per key. This tests analysis, not execution."""
    library = catalog()
    entries = library["entries"]
    buttons, bars = library.get("buttons", {}), library.get("progress_bars", {})
    missing_buttons = {k for e in entries.values() for k in e.get("scripted_button", ())} - buttons.keys()
    missing_bars = {k for e in entries.values() for k in e.get("scripted_progress_bar", ())} - bars.keys()
    dto = Snapshot(Date(1836, 1, 1), "", {}, None, None, {}, {}, [])
    gd, memory = gamedata.get(), Memory()
    observations = [dict(key=key, instance_id=str(n)) for n, key in enumerate(entries)]
    world = WorldSnapshot.capture(dto, journal={"journal_entries": observations})
    items, report = journal.prioritize(gd, world, derive(gd, world), memory, [])
    plan = ExecutionPlan()
    plan.ledger["journal"] = journal.finalize(report, plan)
    journal.record(memory, plan)
    rows = report["entries"]
    analyzed = {r["key"] for r in rows if r["goal"] and r["reason"] and r["decision"]
                and r["next_review"] and r["feasibility"] and r["id"] in memory.journal["active"]}
    results = dict(entries=len(entries), outcomes=sum(len(e["outcomes"]) for e in entries.values()),
                   buttons=len(buttons), progress_bars=len(bars), analyzed=len(analyzed),
                   specialized=len(entries.keys() & SPECIAL), generic=len(entries.keys() - SPECIAL),
                   missing_analysis=sorted(entries.keys() - analyzed), missing_buttons=sorted(missing_buttons),
                   missing_progress_bars=sorted(missing_bars), entries_without_outcome=sorted(
                       key for key, spec in entries.items() if not spec.get("outcomes")),
                   proposed_without_observations=[i.key for i in items if not i.blocked],
                   purpose="逐键空观测测试，仅证明登记、分析和缺口处理。实际行动需按战役回执核对。")
    if library.get("error"):
        results["error"] = library["error"]
    if entry:
        results["example"] = next((r for r in rows if r["key"] == entry), None)
    results["ok"] = bool(entries and not missing_bars and not missing_buttons
                         and len(analyzed) == len(entries) and not results["proposed_without_observations"])
    return results


def audit_months(path, entry=None):
    """Count distinct action receipts even when one order serves several entries."""
    seen, recent, closed = set(), {}, {}
    actions, decisions, missing = Counter(), Counter(), Counter()
    dates, skipped, malformed, reports, updates = set(), 0, 0, 0, 0
    path = Path(path)
    status = path.with_name("status.json")
    state = resolve_history(path.parent, load_json(status)) if status.exists() else {}
    awaiting, planned = Counter(), Counter()
    keys, cases, daily = set(), set(), set()
    linked, conflicting = set(), set()
    complete = observations = analyzed = 0
    unfinished = False
    for line in active_log_lines(path, state):
        if not line.endswith(b"\n"):
            unfinished = True
            continue
        try:
            month = json.loads(line)
            if not isinstance(month, dict):
                raise ValueError
        except ValueError:
            malformed += 1
            continue
        metrics = month.get("metrics")
        monthly = month.get("journal_review") or (metrics.get("journal_review") if isinstance(metrics, dict) else None)
        weekly = [change.get("review") for change in month.get("journal_updates") or () if isinstance(change, dict)]
        changes = [r for r in (monthly, *weekly) if isinstance(r, dict) and "entries" in r]
        if not changes:
            skipped += 1
            continue
        receipts = {(r.get("date"), r.get("kind"), r.get("id")): r.get("status")
                    for r in month.get("receipts") or () if isinstance(r, dict)}
        for report in changes:
            if not report.get("date") or not isinstance(report["entries"], list):
                malformed += 1
                continue
            reports += 1
            updates += int(report is not monthly)
            complete += int(report is monthly and report.get("complete") is True)
            day = report["date"]
            dates.add(day)
            for row in report["entries"]:
                if not isinstance(row, dict) or not (row.get("key") and row.get("id")):
                    malformed += 1
                    continue
                if entry and row["key"] != entry:
                    continue
                recent[row["id"]] = row
                decisions[row.get("decision") or "missing"] += 1
                keys.add(row["key"])
                cases.add(row["id"])
                daily.add((day, row["id"]))
                observations += 1
                analyzed += int(all(row.get(field) for field in ("decision", "goal", "reason", "feasibility", "next_review")))
                for item in row.get("gaps", ()):
                    missing[item["code"]] += 1
                for action in row.get("actions", ()):
                    key = day, action.get("kind"), action["id"]
                    identity = *key, action["status"], action.get("result")
                    if identity in seen:
                        continue
                    seen.add(identity)
                    planned[action["status"]] += 1
                    if action["status"] == "approved":
                        result = action.get("result")
                        if key in receipts:
                            linked.add(key)
                            if result and receipts[key] != result:
                                conflicting.add(key)
                            result = receipts[key]
                        if result:
                            actions[result] += 1
                        else:
                            awaiting[action.get("kind", "unknown")] += 1
            for case in report.get("closed", ()):
                if not entry or case["key"] == entry:
                    closed[case["id"]] = case
                    recent.pop(case["id"], None)
    fields = ("id", "key", "instance_id", "name", "last_seen", "deadline", "days_left",
              "trend", "goal", "decision", "reason", "last_action", "gaps")
    latest = sorted(recent.values(), key=lambda r: r.get("days_left") if r.get("days_left") is not None else 10**9)
    return dict(reports=reports, weekly_updates=updates, game_days=len(dates), without_review=skipped, malformed=malformed,
                complete_monthly=complete, entry_keys=sorted(keys), instances=len(cases), case_days=len(daily),
                observed_rows=observations, analyzed_rows=analyzed, linked_receipts=len(linked),
                conflicting_receipts=len(conflicting),
                decisions=dict(decisions), distinct_actions=dict(actions), plan_results=dict(planned),
                pending_by_kind=dict(awaiting), unfinished_tail=unfinished, gap_types=dict(missing),
                latest=[{k: row.get(k) for k in fields} for row in latest], closed=list(closed.values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", help="追加检查指定战役的 months.jsonl")
    parser.add_argument("--entry", help="指定条目类型，包含所有实例")
    parser.add_argument("--json", action="store_true", help="输出完整结构化审计")
    args = parser.parse_args(argv)
    static = audit_catalog(args.entry)
    result = {"catalog": static}
    if args.campaign:
        path = ROOT / "logs" / "campaigns" / valid_label(args.campaign) / "months.jsonl"
        result["campaign"] = audit_months(path, args.entry)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(f"日志登记与分析 {static['analyzed']}/{static['entries']}，专用规则 {static['specialized']}，"
              f"通用条件分析 {static['generic']}，结局 {static['outcomes']}。")
        print(f"按钮定义 {static['buttons']}，进度条定义 {static['progress_bars']}。{static['purpose']}")
        if not static["ok"]:
            print(json.dumps(static, ensure_ascii=False))
        if args.entry and static.get("example"):
            row = static["example"]
            print(f"空观测示例  {row['name']}  {row['goal']}  {row['reason']}")
        if "campaign" in result:
            live = result["campaign"]
            print(f"战役记录 {live['reports']} 份，含周中复查 {live['weekly_updates']} 份，未含日志分析 {live['without_review']} 份，"
                  f"损坏 {live['malformed']} 份，观测后结案 {len(live['closed'])} 例。")
            print(f"实测 {len(live['entry_keys'])} 类、{live['instances']} 个实例，完整月度计划 {live['complete_monthly']} 份，"
                  f"有目标、可行性、决策、理由和复查日期的观测 {live['analyzed_rows']}/{live['observed_rows']}。"
                  f"已关联执行回执 {live['linked_receipts']} 条，冲突 {live['conflicting_receipts']} 条。")
            print("计划", live["plan_results"], "动作回执", live["distinct_actions"],
                  "待核实", live["pending_by_kind"], "缺口", live["gap_types"])
            for row in live["latest"]:
                print(f"{row['last_seen']} {row['id']} {row['name']}  {row['decision']}  {row['reason']}")
    return 0 if static["ok"] and not result.get("campaign", {}).get("malformed") else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
