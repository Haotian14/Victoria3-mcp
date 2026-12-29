"""一条命令启动、管理或恢复独立的 Victoria 3 单机战役。"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent.campaign import (ACTIVE, LOGS, Campaign, Date, active_log_lines, latest,  # noqa: E402
                            load_json, log_join, valid_label)
from agent.session import SessionBusy, writer_lease  # noqa: E402
from agent.legacy_history import resolve_history  # noqa: E402


def parser():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="mode", required=True)
    for cmd, desc in (("new", "启动原生 1836 新局"), ("load", "载入本地存档"),
                      ("branch", "从本程序的阶段存档和配对记忆开始独立分支"),
                      ("resume", "接续本程序的战役"), ("status", "查看进度"), ("stop", "在月末暂停"),
                      ("journal", "只读查看最近一次完整的日志条目计划和行动回执")):
        p = sub.add_parser(cmd, help=desc)
        p.add_argument("--label", help="战役标识（默认新建时自动生成，其他命令取最近一局）")
        if cmd == "load":
            p.add_argument("save", help="存档文件名，不带 .v3")
        if cmd == "branch":
            p.add_argument("save", help="原战役标识")
            p.add_argument("--year", type=int, required=True, help="要使用的独立存档年份")
        if cmd == "stop":
            p.add_argument("--at-save", action="store_true", help="等下次年度存档写完并保留独立副本后停止")
        if cmd == "journal":
            p.add_argument("--entry", metavar="KEY", help="只查看指定条目键的所有实例")
            p.add_argument("--json", action="store_true", help="输出结构化计划、缺口与最近 10 条结案")
        if cmd == "resume":
            p.add_argument("--reload", action="store_true",
                           help="在已核验的独立存档处重启游戏并载入配对的策略记忆")
        if cmd in ("new", "load", "branch"):
            p.add_argument("--tag", default="CHI", help="预期玩家国家，默认 CHI")
            guard = p.add_mutually_exclusive_group()
            guard.add_argument("--replace-verified", type=Path, help="仅允许重启持有匹配独立存档回执的已暂停游戏")
            guard.add_argument("--replace-saved", action="store_true",
                               help="若本程序上一局仍暂停在最近的独立存档处，核验后重启。没有游戏进程时正常启动")
        if cmd not in ("status", "stop", "journal"):
            p.add_argument("--strategy", type=Path, help="指定完整策略 JSON。续玩沿用本战役的自定义副本，分支默认用当前策略")
            p.add_argument("--until", type=int, choices=range(1837, 1937), metavar="YEAR",
                           help="推进至该年 1 月，默认玩到 1936，续玩时继承未完成的目标")
            p.add_argument("--foreground", action="store_true", help="前台运行，Ctrl+C 请求月末停止")
    return ap


def busy():
    try:
        with writer_lease(LOGS / "play.lock"):
            return False
    except SessionBusy:
        return True


def describe(folder, stop, at_save=False):
    state = load_json(folder / "status.json")
    active = state["status"] in ACTIVE and busy()
    if stop:
        if not active or latest() != state["label"]:
            raise ValueError("所选战役当前没有运行")
        (folder / ("stop-at-save" if at_save else "stop")).touch()
        print("已请求年度存档后暂停。" if at_save else "已请求月末暂停，正在完成的操作仍会正常核验。")
    print(f"{state['label']}  {state['status']}  {state.get('date', '-')} → {state['until']}  "
          f"{state.get('months', 0)} 个月  最近存档 {state.get('last_save', '尚无')}")
    if state["status"] in ACTIVE and not active:
        print("工作进程已退出，使用 resume 恢复。")
    if state.get("error"):
        print(state["error"])
    if state.get("final_save_warning"):
        print(state["final_save_warning"])
    if metrics := state.get("metrics"):
        print("  ".join(f"{k}={metrics.get(k)}" for k in ("gdp", "money", "balance", "sol", "radicals",
                                                         "construction_used", "construction", "bureaucracy")))
    print(folder)


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _active_entries(rows, selected, receipts, date):
    active = [row for row in rows if selected(row) and row.get("active") is not False]
    for row in active:
        for action in _rows(row.get("actions")):
            if action.get("status") == "approved" and action.get("id"):
                action["receipts"] = [r for r in receipts if r.get("date") == str(date)
                                      and r.get("id") == action["id"]
                                      and (not r.get("kind") or r["kind"] == action.get("kind"))]
    return active


def _weekly_records(month, start, selected, recent, result):
    """Show interim observations separately. They cannot resolve a missing case."""
    for change in _rows(month.get("journal_updates")):
        review = change.get("review")
        if not isinstance(review, dict) or not isinstance(review.get("entries"), list):
            result["malformed"] += 1
            continue
        try:
            date = Date.parse(str(review.get("date")))
            if date < start or (month.get("end") and date > Date.parse(str(month["end"]))):
                raise ValueError
        except ValueError:
            result["malformed"] += 1
            continue
        active = _active_entries([r for r in _rows(review["entries"]) if r.get("key")],
                                 selected, _rows(month.get("receipts")), date)
        if not active:
            continue
        reasons = change.get("reasons")
        item = dict(date=str(date), reasons=[s for s in reasons if isinstance(s, str)] if isinstance(reasons, list)
                    else [], entries=active, gaps=_rows(review.get("gaps")))
        # Several events on the same paused day can trigger identical checks.
        if item not in recent:
            recent.append(item)


def journal_report(folder, entry=None):
    """Read the last complete plan and bounded case history without taking a lease."""
    if not folder.is_dir():
        raise ValueError(f"找不到战役 {folder.name}")
    path = folder / "months.jsonl"
    result = dict(label=folder.name, entry=entry, date=None, complete=False, entries=[], missing=[],
                  closed=[], gaps=[], latest_date=None, latest_gaps=[], newer_records=0,
                  malformed=0, unfinished_tail=False, rollbacks=0, weekly_updates=[], ahead_of_status=False)
    if not path.exists():
        return result

    def selected(row):
        return not entry or row.get("key") == entry

    recent = deque(maxlen=10)
    weekly = deque(maxlen=10)
    previous = None
    status = folder / "status.json"
    state = resolve_history(folder, load_json(status)) if status.exists() else {}
    for line in active_log_lines(path, state):
        if not line.strip():
            continue
        try:
            month = json.loads(line)
        except ValueError:
            if line.endswith(b"\n"):
                result["malformed"] += 1
            else:
                result["unfinished_tail"] = True
            continue
        if not isinstance(month, dict):
            result["malformed"] += 1
            continue
        review = month.get("journal_review")
        if not review and isinstance(month.get("metrics"), dict):
            review = month["metrics"].get("journal_review")
        if not isinstance(review, dict):
            review = {}
        try:
            date = Date.parse(str(review.get("date") or month.get("start")))
            finish = Date.parse(str(month.get("end") or date))
            if finish < date:
                raise ValueError
        except ValueError:
            result["malformed"] += 1
            continue
        if previous and date < previous and not log_join(state, previous, date):
            # A reload supersedes the previously observed future, including its closures.
            recent.clear()
            weekly.clear()
            result.update(date=None, complete=False, entries=[], gaps=[], missing=[], newer_records=0)
            result["rollbacks"] += 1
        previous = finish
        result["latest_date"] = str(date)
        rows = review.get("entries")
        if (review.get("complete") is not True or not isinstance(rows, list)
                or not all(isinstance(row, dict) and row.get("key") for row in rows)):
            result["newer_records"] += 1
            result["latest_gaps"] = _rows(review.get("gaps"))
            _weekly_records(month, date, selected, weekly, result)
            continue

        # Never carry a previously active instance into a newer complete scan.
        active = _active_entries(rows, selected, _rows(month.get("receipts")), date)
        weekly.clear()
        _weekly_records(month, date, selected, weekly, result)
        for case in _rows(review.get("closed")):
            if selected(case) and case not in recent:
                recent.append(case)
        result.update(date=str(date), complete=True, entries=active, gaps=_rows(review.get("gaps")),
                      missing=[r for r in _rows(review.get("missing")) if selected(r)],
                      latest_gaps=[], newer_records=0)
    result["closed"] = list(reversed(recent))
    result["weekly_updates"] = list(weekly)
    # A new endpoint can precede status.json by a few milliseconds. A disk
    # fallback can also move the live game behind the last archived decision.
    if previous and status.exists():
        current = load_json(status).get("date")
        if current and Date.parse(current) < previous and not log_join(state, previous, current):
            result.update(date=None, complete=False, entries=[], missing=[], closed=[], weekly_updates=[],
                          latest_date=current, latest_gaps=[], newer_records=0, gaps=[], ahead_of_status=True)
    return result


def _print_gaps(gaps):
    for item in _rows(gaps):
        print(f"  缺口 {item.get('code', '-')}  {item.get('field', '-')}  {item.get('reason', '-')}")


def _print_entry(row):
    risk = {"critical": "紧急", "high": "高", "normal": "常规"}
    decisions = {"act": "安排执行", "defer": "暂缓", "observe": "观察", "await_resolution": "等待结算",
                 "decline": "拒绝", "execute": "计划执行", "propose": "提议"}
    trend = {"rising": "上升", "falling": "下降", "steady": "持平", "new": "首次读数", "unmeasured": "未测量"}
    token = row.get("instance_id")
    print(f"\n{row.get('name') or row['key']}  {row.get('id') or row['key']}  "
          f"游戏实例 {token if token is not None else '未记录'}  风险 {risk.get(row.get('risk'), '未知')}")
    print(f"  目标 {row.get('goal') or '未记录'}")
    if row.get("target"):
        print(f"  对象 {row['target']}")
    progress = []
    for bar in _rows(row.get("progress")):
        value, target, ratio = bar.get("value"), bar.get("target"), bar.get("ratio")
        amount = f"{value if value is not None else '?'} / {target if target is not None else '?'}"
        if isinstance(ratio, (int, float)):
            amount += f"（{ratio:.1%}）"
        if bar.get("eta_days") is not None:
            amount += f"  预计还需 {bar['eta_days']} 天"
        name = bar.get("name") or (bar.get("key") if bar.get("kind") == "bar" else "")
        progress.append(f"{name or ''} {amount} {trend.get(bar.get('trend'), '')}".strip())
    days = row.get("days_left")
    deadline = row.get("deadline") or "未记录"
    if days is not None:
        deadline += f"（剩余 {days} 天）"
    print(f"  进度 {'，'.join(progress) or '未记录'}  截止 {deadline}  复核 {row.get('next_review') or '未记录'}")
    decision = row.get("decision")
    print(f"  决策 {decisions.get(decision, decision or '未记录')}  {row.get('reason') or ''}")
    if row.get("failure_cost"):
        print("  失败或超时影响 " + "，".join(map(str, row["failure_cost"])))
    for option in _rows(row.get("options")):
        state = "已选" if option.get("selected") else "冷却中" if option.get("cooldown") else (
            "可用" if option.get("possible") else "不可用")
        cost = "" if option.get("cost") is None else f"  费用 {option['cost']}"
        print(f"  按钮 {option.get('name') or option.get('key')}  {state}{cost}  "
              f"{decisions.get(option.get('decision'), '未记录')}  {option.get('reason') or ''}")
    for action in _rows(row.get("actions")):
        if action.get("status") == "rejected":
            print(f"  计划未通过 {action.get('id')}  {action.get('reason') or action.get('code', '')}")
            continue
        receipts = _rows(action.get("receipts"))
        results = [f"{r.get('status', '-')} {r.get('detail') or ''}".strip() for r in receipts]
        if receipts and action.get("result") and action["result"] not in {r.get("status") for r in receipts}:
            results.append(f"与计划附带结果 {action['result']} 不一致")
        status = "已批准" if action.get("status") == "approved" else action.get("status", "-")
        print(f"  行动 {action.get('id')}  计划 {status}  "
              f"回执 {'，'.join(results) or action.get('result') or '未见回执'}")
    last = row.get("last_action")
    if last and isinstance(last, dict):
        print(f"  最近行动 {last.get('date')}  {last.get('id')}  {last.get('status')}")
    _print_gaps(row.get("gaps"))


def describe_journal(report):
    scope = f"  筛选 {report['entry']}" if report["entry"] else ""
    if report["ahead_of_status"]:
        print(f"{report['label']}{scope}  当前日期 {report['latest_date']} 早于记录端点，等待存档恢复或状态同步。")
        return
    if report["complete"]:
        print(f"{report['label']}{scope}  完整计划 {report['date']}  活跃实例 {len(report['entries'])}")
    else:
        print(f"{report['label']}{scope}  尚无完整的日志管理计划。旧记录无法还原未保存的决策。")
    if report["rollbacks"]:
        print("检测到日期回退，已排除回退前的计划与结案。")
    if report["newer_records"]:
        print(f"截至 {report['latest_date']}，另有 {report['newer_records']} 条记录未含完整计划。")
    if report["malformed"] or report["unfinished_tail"]:
        print(f"已跳过 {report['malformed']} 条损坏记录" + ("和未写完的末行。" if report["unfinished_tail"] else "。"))
    _print_gaps(report["latest_gaps"])
    _print_gaps(report["gaps"])
    for row in report["entries"]:
        _print_entry(row)
    for case in report["missing"]:
        print(f"暂未见 {case.get('id') or case.get('key')}  自 {case.get('missing_since')} 起，等待复核")
    known = {row.get("id") for row in report["entries"] if row.get("id")}
    for change in report["weekly_updates"]:
        print(f"周中复查 {change['date']}  {'，'.join(change['reasons'])}  等待月度核验")
        _print_gaps(change["gaps"])
        for row in change["entries"]:
            if row.get("id") not in known or row.get("actions") or row.get("risk") in ("critical", "high"):
                _print_entry(row)
    for case in report["closed"]:
        outcome = case.get("outcome") or "结果未知"
        if outcome == "disappeared":
            outcome = "观测中消失，结果未确认"
        print(f"最近结案 {case.get('date')}  {case.get('name', '')}  {case.get('id') or case.get('key')}  "
              f"{outcome}  {case.get('reason') or ''}")


def detach(folder, label, argv):
    if busy():
        raise SessionBusy("已有自动游玩或其他游戏写入正在运行")
    opts = (dict(creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            if os.name == "nt" else dict(start_new_session=True))
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "worker.log"
    command = [sys.executable, "-X", "utf8", "-u", str(Path(__file__).resolve()),
               *argv, "--label", label, "--foreground"]
    with log.open("ab") as out:
        worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                  close_fds=True, **opts)
    for _ in range(150):
        if worker.poll() is not None:
            if worker.returncode:
                print(log.read_text(encoding="utf-8", errors="replace")[-800:], file=sys.stderr)
            return worker.returncode
        path = folder / "status.json"
        if path.exists() and load_json(path).get("worker") == worker.pid:
            break
        time.sleep(.1)
    print(f"已启动后台进程 {worker.pid}  战役 {label}\n日志 {log}\n查看进度  python scripts/campaign.py status")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    new = args.mode in ("new", "load", "branch")
    label = valid_label(args.label or (datetime.now().strftime("run_%Y%m%d_%H%M%S") if new else latest()))
    folder = LOGS / "campaigns" / label
    if args.mode == "journal":
        report = journal_report(folder, args.entry)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            describe_journal(report)
        return 0
    if args.mode in ("status", "stop"):
        describe(folder, args.mode == "stop", getattr(args, "at_save", False))
        return 0
    if not args.foreground:
        return detach(folder, label, argv)
    from agent import server
    logging.getLogger("httpx").setLevel(logging.WARNING)
    task = Campaign(server, label)
    signal.signal(signal.SIGINT, lambda *_: task.stop_file.touch())
    task.run(args.mode, until=Date(args.until, 1, 1) if args.until else None,
             tag=getattr(args, "tag", "CHI").upper(), source=getattr(args, "save", ""),
             replace="latest" if getattr(args, "replace_saved", False) else getattr(args, "replace_verified", None),
             reload_save=getattr(args, "reload", False),
             year=getattr(args, "year", None), strategy=args.strategy)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"{type(exc).__name__}  {exc}", file=sys.stderr)
        sys.exit(2)
