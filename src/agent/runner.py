"""Monthly orchestration and clock control. Policies and writes live elsewhere."""
from __future__ import annotations

import os
import time
from copy import deepcopy
from typing import Any, Callable, Mapping

from agent import gamedata, observe, perception
from agent.actions import Actions, ActionStatus
from agent.coverage import Coverage
from agent.bridge import Bridge, BridgeError
from agent.campaign_history import append_jsonl, record_decision
from agent.executor import execute
from agent.game import Clock
from agent.memory import Memory
from agent.strategy import budget, decrees, defense, journal, plan as planner
from agent.strategy.facts import Treasury, amount
from agent.telemetry import expansion_review, metrics, _situation_alerts, _je_detail

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
LOG_DIR = os.path.join(ROOT, "logs")


class FiscalStop(RuntimeError):
    """护栏无法自动消除风险时，暂停诊断，保留全部记录。"""


class StopRequested(RuntimeError):
    """A cooperative stop, with the current monthly decision already recorded."""


def record_fiscal(snap: observe.Snapshot, mem: Memory, note: Callable[[str], None], cadence: str) -> None:
    m = metrics(snap)
    unity = snap.country.get("fragile_unity") if snap.country.get("tag") == "CHI" else mem.fragile_unity
    m.update(label=mem.label, cadence=cadence, fragile_unity=unity,
             emergency=budget.emergency(snap), law_stall=mem.law_stall, enacting=mem.enacting)
    mem.fiscal_history.append(m)
    os.makedirs(LOG_DIR, exist_ok=True)
    append_jsonl(os.path.join(LOG_DIR, "fiscal.jsonl"), m)
    def fmt(key: str) -> str:
        value = m.get(key)
        return "?" if value is None else f"{value:,.0f}"
    note(f"    财政[{snap.date}/{cadence}] income={fmt('income')} expenses={fmt('expenses')} "
         f"balance={fmt('balance')} money={fmt('money')} credit_left={fmt('credit_left')} "
         f"interest={fmt('interest')} military={fmt('military')} subsidies={fmt('subsidies')} "
         f"construction_goods={fmt('construction_goods')} institutions(官僚)={fmt('institutions')} "
         f"army_size={fmt('army_size')} default={m.get('in_default')} unity={unity} loan_penalty={m.get('loan_penalty')}")
    if m.get('law_enactment'):
        note(f"    立法[{snap.date}/{cadence}] {m['law_enactment']}")


def law_vanished(prev: str | None, snap: observe.Snapshot) -> bool:
    """上个月在推的法，这个月既不是现行法、也不在推：说明失败/被取消。
    完成的法会变成现行法，仍留在 snap.laws 里，所以不会被误判。"""
    if not prev:
        return False
    return all(law.key != prev for law in snap.laws.values())


def advise(b: Bridge, mem: Memory | None = None):
    memory = mem or Memory()
    world = perception.capture(b, pm_offset=memory.pm_offset)
    if memory.last_step_date == str(world.date) and memory.last_step_result:
        return world, planner.ExecutionPlan(interrupt="already_executed")
    validate(world)
    return world, planner.prepare(gamedata.get(), world, memory)


def validate(world):
    c = world.country
    missing = [k for k in ("money", "expenses", "balance", "income", "credit_left", "credit_max", "army_size")
               if not amount(c.get(k))]
    missing.extend(k for k in ("in_default", "bankrupt", "construction_paused") if c.get(k) is None)
    if missing:
        raise FiscalStop(f"关键财政观测缺失 {missing}")
    treasury = Treasury.read(c)
    if treasury.hazard or treasury.runway is not None and treasury.runway <= 4:
        raise FiscalStop(treasury.hazard or "现金不足四周赤字")


def step(b: Bridge, mem: Memory, note: Callable[[str], None] = lambda s: None,
         checkpoint: Callable[[Memory], None] | None = None) -> dict[str, Any]:
    world, plan = advise(b, mem)
    day = str(world.date)
    if mem.last_step_date == day and mem.last_step_result is not None:
        return {**deepcopy(mem.last_step_result), "reused": True}
    mem.last_observed_date = day
    initial = plan.to_dict()
    replans, results, receipts = [], [], []
    for _ in range(32):
        changed = perception.drift(b, world)
        if changed:
            if replans and replans[-1]["reason"] == "state_changed":
                raise FiscalStop("执行前状态持续变化，停止发送")
            world, plan = advise(b, mem)
            if str(world.date) != day:
                raise FiscalStop("执行前日期已改变")
            replans.append(dict(reason="state_changed", fields=changed, plan=plan.to_dict()))
            continue
        if plan.interrupt == "event" and not plan.approved:
            raise FiscalStop("事件没有安全选项，停止推进")
        ids = [entry["id"] for entry in (plan.ledger.get("journal") or {}).get("entries", ())
               if entry.get("id") and entry.get("active") is not False]
        record_decision(world, mem, plan, ids)
        journal.record(mem, plan)
        mem.step_in_progress = day
        if checkpoint:
            checkpoint(mem)
        if not plan.interrupt:
            facts = plan.facts
            if law_vanished(mem.enacting, world) and not facts.enacting:
                mem.blocked[mem.enacting] = facts.month + 24
            mem.enacting, mem.fragile_unity = facts.enacting, facts.unity
            m = metrics(world)
            if facts.funding:
                m["construction_funding"] = facts.funding.report()
            m["construction_plan"] = dict(plan.construction()["budget"], expansion=expansion_review(plan))
            if facts.trade_reform:
                m["trade_reform"] = facts.trade_reform.report()
            m["journal_review"] = plan.ledger.get("journal", {})
            mem.history.append(m)
            decree_history = decrees.history(world, mem)
            mem.previous = {k: m.get(k) for k in ("date", "sol", "radicals")}
            mem.previous["journal_ids"] = ids
            if decree_history:
                mem.previous["decrees"] = decree_history
            # Store only the last complete monthly market, never an interrupt
            # snapshot or a forecast. Partial and legacy checkpoints stay usable.
            if world.prices:
                mem.previous["goods"] = {key: {k: row.get(k) for k in ("buy", "sell", "price", "base")}
                                         for key, row in world.prices.items() if isinstance(row, Mapping)}
            if facts.funding:
                mem.previous["construction_funding"] = facts.funding.history()
            if facts.reform_basis:
                mem.previous["reform_basis"] = facts.reform_basis
                law, observed, _ = facts.reform_basis
                m["reform_preparation"] = dict(law=law, observed_month=observed,
                                               age_months=facts.month - observed, target=facts.reform_target,
                                               available=world.country.get("bureaucracy"))
            mem.situation = _situation_alerts(world, mem)
            note(f"[{day}] {world.name}  " + "，".join(mem.situation))
            for e in world.journal.get("journal_entries", ()):
                if e.get("can_complete"):
                    note(_je_detail(e, world))
            record_fiscal(world, mem, note, "monthly")
        batch = execute(b, plan, world, mem, note)
        journal.record(mem, plan, batch)
        results.extend(batch)
        receipts.extend(dict(id=i.key, **r.to_dict()) for i, r in zip(plan.approved, batch))
        if not plan.interrupt:
            break
        world, plan = advise(b, mem)
        if str(world.date) != day:
            raise FiscalStop("事件后日期变化")
        replans.append(dict(reason="event", plan=plan.to_dict()))
    else:
        raise FiscalStop("连续事件尚未结束")
    mem.finish_month(facts.month, any(i.kind == "reform_government" and r.status == ActionStatus.APPLIED
                                     for i, r in zip(plan.approved, batch)))
    result = dict(date=day, metrics=m, results=[str(r) for r in results], action_results=receipts,
                  execution_plan=initial, replans=replans, construction_plan=plan.construction())
    mem.last_step_date, mem.last_step_result, mem.step_in_progress = day, result, None
    if checkpoint:
        checkpoint(mem)
    return result


def monitor(b, mem, note, checkpoint=None):
    """Recheck active conflicts, events, urgent journal changes and treasury risks."""
    # Each full Qing scan reads all five building lists in every state. A
    # normal, event-free week needs only the national balance sheet. Escalate
    # to the complete interrupt planner before making any decision or write.
    name, country, tax, tech, date = observe.country(b)
    quick = observe.Snapshot(date, name, country, tax, tech, {}, {}, [])
    validate(quick)
    player = Actions(b)
    reasons = (journal.alerts(mem, date, country, player.journal_index())
               if mem.journal.get("last_complete") else [])
    if reasons:
        note(f"    日志复查 [{date}] " + "，".join(reasons))
    if not reasons and not budget.emergency(quick) and not player.events():
        if not country.get("conflict"):
            record_fiscal(quick, mem, note, "weekly")
            return
        # A stalled war often has neither an invasion nor a new order to
        # give. Keep weekly military observations without scanning 40 states.
        alert = observe.WorldSnapshot.capture(quick, **perception.conflict_readings(Coverage(b)))
        if not any(defense.responses(alert, urgent=True)):
            record_fiscal(alert, mem, note, "weekly")
            return
    for _ in range(32):
        # A new journal objective may need the whole economy or a legal
        # feasibility check. Always use interrupt policies, never another
        # monthly construction/PM/tax cycle.
        world = perception.capture(b, urgent=not reasons)
        validate(world)
        plan = planner.prepare(gamedata.get(), world, mem, urgent=True)
        if plan.interrupt and not plan.approved:
            raise FiscalStop("事件没有安全选项")
        journal.record(mem, plan)
        if plan.approved:
            mem.interrupt_in_progress = str(world.date)
            if checkpoint:
                checkpoint(mem)
            batch = execute(b, plan, world, mem, note)
            journal.record(mem, plan, batch)
            mem.interrupt_in_progress = None
            if checkpoint:
                checkpoint(mem)
        review = plan.ledger.get("journal") or {}
        if review.get("entries") and (reasons or any(i.kind == "journal" for i in plan.approved)):
            mem.journal_updates.append(dict(reasons=reasons, review=review))
        if not plan.interrupt:
            record_fiscal(world, mem, note, "weekly")
            return
    raise FiscalStop("连续事件尚未结束")


def _record(summary: dict[str, Any]) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    append_jsonl(os.path.join(LOG_DIR, "runs.jsonl"), summary)


def play(b: Bridge, months: int = 12, verbose: Callable[[str], None] | None = None,
         label: str = "", act: bool = True, mem: Memory | None = None,
         checkpoint: Callable[[Memory], None] | None = None) -> dict[str, Any]:
    """从当前日期起每月决策一次，共 months 个月，结束时写一行 logs/runs.jsonl。
    act=False 是基线：不做任何动作（游戏 AI 不接管玩家国家），只按月记录同样的指标。"""
    if not isinstance(months, int) or isinstance(months, bool) or months <= 0:
        raise ValueError("months 必须是正整数")
    mem = mem if mem is not None else Memory()
    mem.label = label or ("strategy" if act else "baseline")
    history_start, fiscal_start, log_start = len(mem.history), len(mem.fiscal_history), len(mem.log)
    action_start = len(mem.action_log)
    journal_start = len(mem.journal_updates)
    counts_start = {kind: list(counts) for kind, counts in mem.counts.items()}
    outcomes_start = {kind: dict(counts) for kind, counts in mem.outcome_counts.items()}
    clock = Clock(b)
    clock.pause()

    def note(line: str) -> None:
        mem.log.append(line)
        if verbose:
            verbose(line)

    t0 = time.time()
    start = clock.date()
    name = None
    error_type = None
    stopped = f"已走满 {months} 个月"
    for _ in range(months):
        try:
            if act and os.path.exists(os.path.join(LOG_DIR, "stop-play")):
                raise StopRequested()
            if act:
                now = clock.date()
                if mem.advance_to and now >= observe.Date.parse(mem.advance_to):
                    mem.advance_to = None
                if mem.advance_to:
                    if now.next_month() != observe.Date.parse(mem.advance_to) or not mem.last_step_result:
                        raise FiscalStop("推进目标与上次决策不符")
                    note(f"[{now}] 续走至 {mem.advance_to}，不重复当月决策")
                    mem.history.append(metrics(observe.snapshot(b, with_buildings=False)))
                else:
                    before_step = len(mem.history)
                    result = step(b, mem, note, checkpoint=checkpoint)
                    if len(mem.history) == before_step:
                        # A preceding standalone step already acted on this date.
                        mem.history.append(deepcopy(result["metrics"]))
                    mem.advance_to = str(now.next_month())
                    if checkpoint:
                        checkpoint(mem)
            else:
                snap = observe.snapshot(b, with_buildings=False)
                mem.history.append(metrics(snap))
                note(f"[{snap.date}] GDP {snap.country.get('gdp') or 0:,.0f}（基线，不干预）")
            if act:
                last_check = {"day": None}

                def on_tick() -> None:
                    if os.path.exists(os.path.join(LOG_DIR, "stop-play")):
                        raise StopRequested()
                    from datetime import date as calendar_date
                    now = clock.date()
                    ordinal = calendar_date(now.year, now.month, now.day).toordinal()
                    due = last_check["day"] is None or ordinal - last_check["day"] >= 7
                    if due or Actions(b).events():
                        clock.pause()
                        monitor(b, mem, note, checkpoint)
                        last_check["day"] = ordinal
                        clock.resume()

                callback = on_tick
            else:
                callback = None
            target = observe.Date.parse(mem.advance_to) if act else clock.date().next_month()
            reached = clock.run_until(target, on_tick=callback)
            mem.last_observed_date = str(reached)
            mem.advance_to = None
            if checkpoint:
                checkpoint(mem)
        except StopRequested:
            stopped = "主动停止"
            note(stopped)
            break
        except Exception as exc:      # 记一笔再停，已走的月份照样记入 runs.jsonl
            error_type = type(exc).__name__
            stopped = f"出错：{type(exc).__name__}: {exc}"
            note(stopped)
            break
    snapshot_retries = 0
    try:
        # The monthly clock and any writes have already run. Retry just the
        # read, never another step or another run_until on a missing receipt.
        for delay in (.2, .7, None):
            try:
                final_snap = observe.snapshot(b, with_buildings=False)
                break
            except (BridgeError, TimeoutError) as exc:
                if error_type or delay is None:
                    raise
                snapshot_retries += 1
                note(f"月末读回暂时失败，{delay} 秒后重新读取 {exc}")
                time.sleep(delay)
        name = final_snap.name
        mem.history.append(metrics(final_snap))
        mem.last_observed_date = str(final_snap.date)
        record_fiscal(final_snap, mem, note, "final")
    except Exception as exc:
        if not error_type:
            error_type = type(exc).__name__
            stopped = f"出错：结束读回失败 {error_type}: {exc}"
            note(stopped)
    if checkpoint:
        checkpoint(mem)
    history = mem.history[history_start:]
    counts = {kind: [count - counts_start.get(kind, [0, 0])[i] for i, count in enumerate(values)]
              for kind, values in mem.counts.items()
              if values != counts_start.get(kind, [0, 0])}
    outcomes = {kind: {status: count - outcomes_start.get(kind, {}).get(status, 0)
                       for status, count in values.items()
                       if count != outcomes_start.get(kind, {}).get(status, 0)}
                for kind, values in mem.outcome_counts.items()
                if values != outcomes_start.get(kind, {})}
    summary = {
        "t": time.strftime("%Y-%m-%d %H:%M:%S"), "label": label or ("strategy" if act else "baseline"),
        "stopped": stopped, "country": name, "error_type": error_type, "snapshot_retries": snapshot_retries,
        "start": str(start), "end": history[-1]["date"] if history else None,
        "months": (observe.Date.parse(history[-1]["date"]).months_since(start) if history else 0),
        "seconds": round(time.time() - t0),
        "start_metrics": history[0] if history else None,
        "end_metrics": history[-1] if history else None,
        "actions": counts, "history": history, "fiscal_history": mem.fiscal_history[fiscal_start:],
        "action_outcomes": outcomes,
        "action_log": mem.action_log[action_start:],
        "journal_updates": mem.journal_updates[journal_start:],
    }
    _record(summary)
    summary["log_tail"] = mem.log[log_start:][-40:]
    return summary
