"""从战役的有效月度记录离线重算当时的决策。

    python scripts/campaign_replay.py --label qing-peace --year 1921
    python scripts/campaign_replay.py --label qing-peace --year 1921 --month 1 --json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent import replay  # noqa: E402
from agent.campaign import LOGS, load_json, valid_label  # noqa: E402
from agent.campaign_history import active_log_lines, log_join  # noqa: E402
from agent.game import Date  # noqa: E402


class NoReplay(ValueError):
    """The selected period has no recorded planning input."""


def report(label, year, *, month=None, logs=None):
    root = Path(logs or LOGS) / "campaigns"
    folder = root / valid_label(label)
    if folder.is_symlink() or folder.is_junction() or folder.resolve().parent != root.resolve():
        raise ValueError("战役目录无效")
    state_file, months_file = folder / "status.json", folder / "months.jsonl"
    for path in (state_file, months_file):
        if path.is_symlink() or path.resolve().parent != folder.resolve() or (path.exists() and not path.is_file()):
            raise ValueError(f"战役记录路径无效 {path.name}")
    state = load_json(state_file) if state_file.exists() else {}
    if state.get("label", label) != label:
        raise ValueError("战役记录标识不一致")
    results, errors = [], []
    previous = last_capture = None
    # An interrupted month may have multiple physical rows. Never look up a
    # file by year alone or reuse the last surviving branch's closing metrics.
    for line in active_log_lines(months_file, state):
        if not line.endswith(b"\n") or not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not row.get("start"):
            raise ValueError("无法定位月度记录的决策日期")
        day = Date.parse(str(row["start"]))
        end = Date.parse(str(row.get("end") or day))
        # Unmarked rollbacks from legacy campaigns only invalidate decisions
        # they could supersede. A 1911 load cannot supersede a 1921 sample.
        if end < day or (last_capture and day <= last_capture and day < previous
                         and not log_join(state, previous, day)):
            raise ValueError(f"月度记录回退至 {day}，无法核对有效分支")
        previous = end
        if day.year != year or (month is not None and day.month != month):
            continue
        if row.get("replay_error"):
            errors.append(dict(date=str(day), error=str(row["replay_error"])))
        refs = row.get("replay")
        if refs is None:
            continue
        for ref in refs if isinstance(refs, list) else [refs]:
            if not isinstance(ref, dict) or ref.get("date") != str(day):
                raise ValueError(f"{day} 的回放与月度记录日期不一致")
            if state.get("tag") and state["tag"] != ref.get("tag"):
                raise ValueError(f"{day} 的回放国家与战役不一致")
            if state.get("date") and day > Date.parse(str(state["date"])):
                raise ValueError(f"{day} 的回放晚于当前战役日期")
            sample = replay.load(folder, ref)
            if state.get("version") and state["version"] != sample.game_version:
                raise ValueError(f"{day} 的回放游戏版本与战役不一致")
            results.append(dict(replay.compare(sample), file=ref["file"], sha256=ref["sha256"]))
            last_capture = day
    if not results:
        period = f"{year} 年" + (f" {month} 月" if month else "")
        detail = f"记录失败，{errors[-1]['error']}" if errors else "旧月报无法还原决策前的工资、税收和策略记忆"
        raise NoReplay(f"{label} 在 {period}没有可回放的决策快照。{detail}。")
    return dict(label=label, year=year, month=month, snapshots=results, errors=errors,
                count=len(results), changed=sum(not row["identical"] for row in results))


def _number(value):
    if value is None:
        return "—"
    if type(value) in (int, float):
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    return str(value)


def _action(row):
    args = json.dumps(row["args"], ensure_ascii=False, separators=(",", ":"))
    return f"{row['id']}  {args}  {row['why']}"


def show(result):
    print(f"{result['label']}  离线重算 {result['count']} 次，{result['changed']} 次有差异。"
          "只比较同一局面的计划，未执行动作或推进游戏。")
    for r in result["snapshots"]:
        state = "计划一致" if r["identical"] else "计划有变化"
        notice = "  当前配置与记录不同" if r["config_changed"] else ""
        print(f"\n{r['date']}  {r['tag']}  {state}  获批 {r['before_count']} → {r['after_count']}{notice}")
        for action in r["added"]:
            print("  +", _action(action))
        for action in r["removed"]:
            rejected = action["rejection"]
            reason = rejected["reason"] if rejected else "当前策略未生成此候选"
            print("  −", _action(action), f"  当前未批准，{reason}")
        for change in r["changed"]:
            before, after = change["before"], change["after"]
            print("  ~", change["id"])
            for key in change["fields"]:
                print(f"    {key}  {before.get(key)} → {after.get(key)}")
        if r["order_changed"]:
            for title, source in (("原顺序", "original"), ("现顺序", "current")):
                print(f"  {title}  " + " → ".join(i["id"] for i in r[source]["approved"]))
        if r["interrupt"][0] != r["interrupt"][1]:
            print(f"  中断条件  {r['interrupt'][0] or '无'} → {r['interrupt'][1] or '无'}")
        fields = {"weekly": "每周预留", "cash": "一次性支出", "projected_balance": "预计周结余",
                  "projected_runway": "预计剩余周数", "authority": "权威", "bureaucracy": "行政",
                  "points": "建造点", "bureaucracy_target": "目标行政", "unit_cost": "每点施工成本"}
        for key, value in r["budget"].items():
            delta = "" if value["delta"] is None else f"（差额 {_number(value['delta'])}）"
            print(f"  {fields.get(key, key)}  {_number(value['before'])} → {_number(value['after'])}{delta}")
    for warning in result["errors"]:
        print(f"  {warning['date']} 该次快照未保存，{warning['error']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅使用已记录的决策输入和当前本地策略，离线比较批准动作及预算。")
    parser.add_argument("--label", required=True, help="战役标识")
    parser.add_argument("--year", required=True, type=int, help="游戏年份，按决策日期选择")
    parser.add_argument("--month", type=int, choices=range(1, 13), help="只回放指定月份")
    parser.add_argument("--json", action="store_true", help="输出完整计划摘要与差异")
    args = parser.parse_args(argv)
    try:
        result = report(args.label, args.year, month=args.month)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        else:
            show(result)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        if args.json:
            print(json.dumps(dict(error=str(exc), label=args.label, year=args.year), ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 1 if isinstance(exc, NoReplay) else 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
