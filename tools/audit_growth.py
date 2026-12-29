"""离线核查同一决策快照的扩容变化。不会启动游戏或修改战役记忆。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent import gamedata, replay  # noqa: E402
from agent.campaign import Date, LOGS, active_log_lines, latest, load_json, valid_label  # noqa: E402
from agent.legacy_history import resolve_history  # noqa: E402
from agent.strategy import growth, materials, plan  # noqa: E402
from agent.strategy.config import cfg, profile  # noqa: E402
from agent.telemetry import expansion_review  # noqa: E402


def _month(day):
    return day.year * 12 + day.month


def _rows(path, state, stream):
    for raw in active_log_lines(path, state, stream=stream):
        if raw.endswith(b"\n") and raw.strip():
            row = json.loads(raw)
            if stream != "fiscal" or row.get("label") == state["label"] and row.get("cadence") == "monthly":
                yield row


def prior_evidence(sample, observations):
    """Reconstruct only the missing paid history. The saved world and public budget remain unchanged."""
    w, memory = sample.world, deepcopy(sample.memory)
    old = memory.previous.get("construction_funding") or {}
    policy = profile(w).get("construction_finance", {})
    spec = policy.get("private_expansion")
    if not spec or not old or "private_history" in old:
        return memory, "原有记忆"
    end = _month(w.date)
    last, history = {}, ()
    for n in range(end - growth.PAID_WINDOW - 1, end):
        row = observations.get(n)
        if not row:
            return memory, "缺少连续月初记录"
        when = Date.parse(row["date"])
        day = date(when.year, when.month, when.day).toordinal()
        if n == end - 1:
            stocks = old.get("stocks") or {}
            if stocks.get("day") != day or stocks.get("pool") != row.get("investment_pool"):
                return memory, "上月余额或日期与记忆不符"
        required = ("construction", "construction_used", "private_construction_used", "government_construction_used",
                    "construction_goods", "investment_income", "government_construction_goods", "income",
                    "private_allocation", "queue_private", "investment_pool", "investment_pool_change",
                    "money", "balance", "expenses")
        if (not all(growth.valid(row.get(k)) for k in required) or not row["construction_used"]
                or row.get("wars") != [] or row.get("conflict") is not False or row.get("emergency") is not False
                or row["balance"] + growth.net_bill(row) <= 0 or row["money"] <= row["expenses"] * policy["cash_weeks"]):
            return memory, "历史财政或冲突条件不足"
        unit = max(policy["unit_floor"], row["construction_goods"] / row["construction_used"])
        limit = max(row["private_allocation"], policy["max_private_share"])
        # No private queue speeds were recorded by the old client. Do not
        # copy a future public project's speed backwards into the sample.
        speed = cfg()["budget"]["construction_recovery"]["project_points"]
        history, _ = growth._private_backlog(SimpleNamespace(country=row), last, day, speed, unit, limit, policy, spec)
        last = dict(private_history=history, stocks=dict(day=day, pool=row["investment_pool"]))
    if len(history) < growth.PAID_WINDOW - 1:
        return memory, "未确认持续私人实付"
    old["private_history"] = history
    return memory, "用相邻财政记录补充旧版实付历史"


def _orders(items):
    chosen = [r for r in items if r["kind"] in ("build", "set_pm") and
              r["args"].get("building") == materials.SECTOR]
    return dict(orders=len(chosen), builds=sum(r["kind"] == "build" for r in chosen),
                upgrades=sum(r["kind"] == "set_pm" for r in chosen))


def _assess(w, memory):
    result = plan.prepare(gamedata.get(), w, memory)
    summary = replay.summarize(result)
    budget = result.ledger.get("construction") or {}
    funding = budget.get("funding") or {}
    return dict(**_orders(summary["approved"]), target=funding.get("target"),
                authorized_private=funding.get("private_expansion_points"),
                short_cash=budget.get("short_cash_used"), payroll=budget.get("sector_payroll"),
                reserved_material=budget.get("private_material"), rejected=expansion_review(result)["rejected"])


def report(label, logs=LOGS):
    root = Path(logs) / "campaigns"
    folder = root / valid_label(label)
    if folder.is_symlink() or folder.is_junction() or folder.resolve().parent != root.resolve():
        raise ValueError("目录与战役标识不符")
    state = resolve_history(folder, load_json(folder / "status.json"))
    if state["label"] != label:
        raise ValueError("战役标识不符")
    observations = {}
    for row in _rows(Path(logs) / "fiscal.jsonl", state, "fiscal"):
        n = _month(Date.parse(row["date"]))
        observations[n] = None if n in observations else row
    results, previous = [], None
    for entry in _rows(folder / "months.jsonl", state, "months"):
        start = Date.parse(entry["start"])
        if previous and _month(start) < _month(previous):
            raise ValueError("存在未核实的时间回退")
        previous = Date.parse(entry.get("end") or entry["start"])
        ref = entry.get("replay")
        if not ref:
            continue
        if (ref.get("date") != str(start) or ref.get("tag") != state["tag"]
                or start > Date.parse(state["date"])):
            raise ValueError("快照与当月身份或日期不符")
        sample = replay.load(folder, ref)
        w = sample.world
        current = _assess(w, sample.memory)
        memory, provenance = prior_evidence(sample, observations)
        adjusted = current if memory.previous == sample.memory.previous else _assess(w, memory)
        original = dict(**_orders(sample.original["approved"]), target=sample.original["budget"].get("funding.target"))
        results.append(dict(date=str(w.date), capacity=w.country.get("construction"), evidence=provenance,
                            original=original, replay=current, with_history=adjusted))
    if not results:
        raise ValueError("本战役暂无可核验的离线决策快照")
    totals = {}
    for field in ("original", "replay", "with_history"):
        totals[field] = dict(snapshots_with_orders=sum(bool(r[field]["orders"]) for r in results),
                             snapshots_with_builds=sum(bool(r[field]["builds"]) for r in results),
                             **{k: sum(r[field][k] for r in results) for k in ("builds", "upgrades")})
    return dict(label=label, samples=len(results), totals=totals,
                sources=dict(Counter(row["evidence"] for row in results)), snapshots=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = report(args.label or latest())
    except (KeyError, ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(f"{data['label']}  {data['samples']} 份独立决策快照。只比较当时会批准的行动，不能加总为实际扩建量。")
        for key, name in (("original", "当时的计划"), ("replay", "按原有记忆重算"), ("with_history", "补齐有证据的实付历史")):
            row = data["totals"][key]
            print(f"{name}  允许扩容 {row['snapshots_with_orders']} 份，其中允许新建 {row['snapshots_with_builds']} 份")
        print("补充资料来源", data["sources"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
