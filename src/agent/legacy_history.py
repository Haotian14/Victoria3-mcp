"""Resolve a pre-offset automatic disk restore solely from campaign evidence.

Read-only callers get an in-memory view for active_log_lines. No game save,
campaign state, journal or fiscal file is opened for writing. Unproven
rewinds must still be rejected by the caller's normal chronology checks.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re

from agent.campaign import Date, checkpoint_control, load_json, signature
from agent.session import RecoveryRequired


@dataclass(frozen=True)
class _Row:
    number: int
    start: int
    end: int
    data: dict


def _require(condition, message):
    if not condition:
        raise ValueError(f"旧版回退无法核对，{message}")


def _one(items, message):
    matches = list(items)
    _require(len(matches) == 1, message)
    return matches[0]


def _anchor(folder, state, day):
    """Check the archived receipt, yearly readings and paired control, never the live save."""
    cp = _one((r for r in state["checkpoints"] if r["game_date"] == day), f"{day} 断点不唯一")
    year = Date.parse(day).year
    receipt = load_json(folder / f"save-{year}.json")
    annual = load_json(folder / f"year-{year}.json")
    keys = ("save", "name", "game_date", "version", "generation", "session", "sha256", "signature", "paused")
    _require(all(receipt[k] == cp[k] for k in keys) and cp["paused"] is True
             and re.fullmatch("[0-9a-f]{64}", cp["sha256"]), f"{day} 存档回执不符")
    _require(cp["name"] == state["country"] == annual["country"] and cp["version"] == state["version"]
             and cp["session"] == state["session"] and annual["tag"] == state["tag"]
             and annual["date"] == day and signature(annual) == cp["signature"], f"{day} 年度签名不符")
    control = checkpoint_control(folder, state, cp)
    _require(control["generation"] == cp["generation"] and control["memory"]["label"] == state["label"],
             f"{day} 控制记录不符")
    return cp, control["memory"]


def _interval(path, day, following, *, label=None):
    """Select two unique annual endpoints plus all physical rows between them."""
    result = []
    complete = False
    needle = label.encode() if label else None
    with path.open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n") or not raw.strip() or (needle and needle not in raw):
                continue
            row = json.loads(raw)
            if label and row.get("label") != label:
                continue
            if label:
                boundary = row["date"] if row.get("cadence") == "final" else None
            else:
                boundary = row.get("end") if row.get("end") != row["start"] else None
            if boundary == day:
                _require(not result, f"{path.name} 的原始年度端点有多个")
            elif not result:
                continue
            elif complete:
                _require(boundary != following, f"{path.name} 的后继年度端点有多个")
                continue
            pos = stream.tell()
            _require(not result or result[-1].end == pos - len(raw), f"{path.name} 中间存在非本战役记录")
            result.append(_Row(number, pos - len(raw), pos, row))
            complete = boundary == following
    _require(complete, f"{path.name} 缺少年度端点")
    return result


def _worker_summary(row):
    m = row["metrics"]
    return (f"{row['start']} → {row['end']}  GDP {m['gdp']}  建造 {m['construction_used']}/{m['construction']}"
            f"  生活 {m['sol']}  周结余 {m['balance']}  行政 {m['bureaucracy']}  {row['seconds']}s")


def _worker_save(cp):
    return f"已核验存档 {cp['save']} {cp['game_date']} {cp['sha256'][:12]}"


def _totals(actions):
    return Counter({(kind, status): count for kind, counts in actions.items() for status, count in counts.items()})


def _verify_months(records, before, after, old_memory, new_memory, worker, restore_index):
    day = before["game_date"]
    starts = [i for i, rec in enumerate(records) if rec.data["start"] == day]
    _require(len(starts) == 2 and starts[0] == 1, "应恰有两个从同一独立档开始的月份序列")
    discarded, active = records[1:starts[1]], records[starts[1]:]
    failure = discarded[-1].data
    _require(failure["start"] == failure["end"] and failure["stopped"].startswith("出错：BridgeError"),
             "读档前没有对应的桥接中断")
    for segment in (discarded, active):
        cursor = Date.parse(day)
        for item in segment:
            row = item.data
            end = Date.parse(row["end"])
            _require(row["start"] == str(cursor) and row["metrics"]["date"] == row["end"],
                     f"月度第 {item.number} 行首尾不连贯")
            if row is not failure:
                _require(end.months_since(cursor) == 1 and row["stopped"].startswith("已走满"),
                         f"月度第 {item.number} 行推进异常")
            cursor = end
    _require(len(active) == 12 and 1 < len(discarded) <= 12, "回退跨度或后继年度不完整")
    # A line about an intended launch alone is not evidence of a successful load.
    # Compare every controller summary on both sides to the actual measurements.
    start = restore_index - len(discarded) - 3
    expected = [_worker_summary(records[0].data), _worker_save(before),
                *(_worker_summary(r.data) for r in discarded), "连接中断 " + failure["stopped"],
                f"从 {before['save']} 回到 {day}", *(_worker_summary(r.data) for r in active), _worker_save(after)]
    _require(start >= 0 and worker[start:start + len(expected)] == expected, "工作进程记录与月度序列不符")
    totals = _totals(old_memory["outcome_counts"])
    for item in active:
        totals.update(_totals(item.data["actions"]))
    _require(new_memory["pm_offset"] - old_memory["pm_offset"] == len(active)
             and totals == _totals(new_memory["outcome_counts"]), "重走后的决策序号或动作统计与下一断点不符")
    return discarded, active


def _check_metrics(record, observed):
    for key in ("date", "money", "population", "gdp", "balance", "construction", "construction_used",
                "bureaucracy", "investment_pool", "sol"):
        _require(record[key] == observed[key], f"{record['date']} 财政与月末读数不符 {key}")


def _verify_fiscal(fiscal, records, discarded, active, before, after):
    """Match the exact per-attempt sequence, including the last unfinished week's readings."""
    initial = fiscal[0].data
    _check_metrics(records[0].data["metrics"], initial)
    _check_metrics(initial, fiscal[1].data)
    for cp, edge in ((before, initial), (after, fiscal[-1].data)):
        sig = cp["signature"]
        _require(all(sig[k] == edge[k] for k in ("date", "money", "population", "gdp", "construction"))
                 and sig["laws"] == edge["law_keys"], f"{cp['game_date']} 财政端点与存档签名不符")
    pos = 1
    for attempt in (*discarded, *active):
        row = attempt.data
        trace = [s.strip() for s in row["log"] if s.strip().startswith("财政[")]
        group = fiscal[pos:pos + len(trace)]
        _require(trace and len(trace) == len(group), f"{row['start']} 财政记录不完整")
        monthly = group[0].data
        _require(monthly["date"] == row["start"] and monthly["cadence"] == "monthly", "月初财政日期不匹配")
        if attempt is active[0]:
            split = pos
            # GDP, market prices and the weekly budget can be recomputed on
            # reload. Compare stable stocks, law identities and queue lengths.
            stable = ("money", "population", "investment_pool", "construction", "law_keys", "tax_level",
                      "queue_government", "queue_private", "researching")
            _require(all(initial[k] == monthly[k] for k in stable), "重新载入的月初存量或法律与原断点不符")
        successful = attempt is not discarded[-1]
        for i, (text, item) in enumerate(zip(trace, group)):
            f = item.data
            cadence = "monthly" if not i else "final" if successful and i == len(group) - 1 else "weekly"
            prefix = (f"财政[{f['date']}/{cadence}] income={f['income']:,.0f} expenses={f['expenses']:,.0f}"
                      f" balance={f['balance']:,.0f} money={f['money']:,.0f}")
            _require(f["cadence"] == cadence and text.startswith(prefix + " "), f"财政第 {item.number} 行与月志不符")
            if i:
                _require(Date.parse(f["date"]) >= Date.parse(group[i - 1].data["date"]),
                         f"财政第 {item.number} 行发生额外回退")
        if successful:
            _require(group[-1].data["cadence"] == "final", "缺少月末财政端点")
            _check_metrics(row["metrics"], group[-1].data)
        pos += len(group)
    _require(pos == len(fiscal), "存在无法配对的财政记录")
    return fiscal[1:split], fiscal[split].data


def _resolve(folder, state, fiscal_path, worker, index, save, day):
    stamp = Date.parse(day)
    _require(stamp.month == stamp.day == 1 and state["label"] == folder.name
             and re.fullmatch(rf"v3mcp_{re.escape(folder.name)}_{stamp.year}(?:_[0-9a-f]{{8}})?", save),
             "非本战役的年度独立存档")
    following = f"{stamp.year + 1}.1.1"
    before, old_memory = _anchor(folder, state, day)
    after, new_memory = _anchor(folder, state, following)
    _require(before["save"] == save and not before.get("log_offsets") and Date.parse(state["date"]) >= Date.parse(following)
             and before["generation"] != after["generation"], "缺少原版独立存档或进程切换证据")
    records = _interval(folder / "months.jsonl", day, following)
    discarded, active = _verify_months(records, before, after, old_memory, new_memory, worker, index)
    fiscal = _interval(fiscal_path, day, following, label=folder.name)
    excluded, restart = _verify_fiscal(fiscal, records, discarded, active, before, after)
    counts = Counter()
    for item in discarded:
        for by_status in item.data["actions"].values():
            counts.update(by_status)
    evidence = dict(worker_line=index + 1, checkpoint_sha256=before["sha256"], control_hash=before["control_hash"],
                    next_checkpoint=following, next_control_hash=after["control_hash"],
                    month_lines=[discarded[0].number, discarded[-1].number],
                    fiscal_lines=[excluded[0].number, excluded[-1].number],
                    excluded_months=len(discarded) - 1, excluded_attempts=len(discarded),
                    excluded_fiscal=dict(Counter(r.data["cadence"] for r in excluded)),
                    excluded_outcomes=dict(counts), excluded_seconds=sum(r.data["seconds"] for r in discarded),
                    interruption=discarded[-1].data["stopped"], checkpoint_gdp=fiscal[0].data["gdp"],
                    reloaded_gdp=restart["gdp"])
    return dict(save=save, game_date=day, live_date=day, from_date=discarded[-1].data["start"],
                months=[discarded[0].start, discarded[-1].end], fiscal=[excluded[0].start, excluded[-1].end],
                legacy_evidence=evidence)


def resolve_history(folder, state, *, fiscal_path=None):
    """Return a copy for read-only consumers. Never persist the inferred restore offsets."""
    folder = Path(folder)
    path = folder / "worker.log"
    if state.get("restores") or not state.get("checkpoints") or not path.is_file():
        return dict(state)
    prefix = re.compile(r"^\d\d:\d\d:\d\d " + re.escape(folder.name) + r" ")
    with path.open("rb") as f:
        worker = []
        for raw in f:
            if raw.endswith(b"\n"):
                line = raw.decode("utf-8-sig").rstrip("\r\n")
                worker.append(prefix.sub("", line) if prefix.match(line) else "")
    markers = [(i, match[1], match[2]) for i, line in enumerate(worker)
               if (match := re.fullmatch(r"从 (\S+) 回到 (\d+\.\d+\.\d+)", line))]
    if not any(i and worker[i - 1].startswith("连接中断 ") for i, _, _ in markers):
        return dict(state)
    index, save, day = _one(markers, "存在多次旧版读档，无法唯一定位")
    path = Path(fiscal_path) if fiscal_path is not None else folder.parent.parent / "fiscal.jsonl"
    try:
        restore = _resolve(folder, state, path, worker, index, save, day)
    except (KeyError, TypeError, AttributeError, IndexError, OSError, RecoveryRequired) as exc:
        raise ValueError(f"旧版回退凭据缺失或不一致，{exc}") from exc
    return {**state, "restores": [restore]}
