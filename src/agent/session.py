"""Persistent automation sessions and one cross-process writer for MCP and CLI.

The bridge has no campaign/load identifier. We conservatively start a new session
when its process, player country or date moves backwards. An external same-date
reload requires reset(); it cannot be inferred reliably from UI expressions.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import fields
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from agent import actions, gamedata, observe, readback, runner
from agent.bridge import Bridge, BridgeError
from agent.game import Clock, Date
from agent.coverage import Coverage
from agent.strategy.config import Decision
from agent.strategy.allocation import Candidate


class SessionBusy(RuntimeError):
    pass


class RecoveryRequired(RuntimeError):
    pass


def check_checkpoint(saved: dict, session_id: str, tag: str, date: str) -> None:
    """Validate a disk checkpoint before launch, and again before binding it."""
    memory = saved.get("memory")
    if (saved.get("schema") != SessionService.SCHEMA or not session_id or saved.get("id") != session_id
            or saved.get("tag") != tag or saved.get("last_date") != date
            or saved.get("operation") or not isinstance(memory, dict)
            or memory.get("last_observed_date") not in (None, date)
            or any(memory.get(k) for k in ("step_in_progress", "interrupt_in_progress", "advance_to", "unconfirmed"))):
        raise RecoveryRequired("策略断点未完整写入，或与存档的会话、国家、日期不一致")


_registry_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_local = threading.local()


@contextmanager
def writer_lease(path: Path):
    """Fail fast across threads/processes, allow nested calls on the owning thread.

    Uses the same byte as the historical play.py lock, so older CLI instances
    also exclude the new service. The POSIX branch permits offline CI.
    """
    key = str(path.resolve())
    with _registry_guard:
        mutex = _locks.setdefault(key, threading.RLock())
    if not mutex.acquire(blocking=False):
        raise SessionBusy("已有自动游玩或玩家操作在运行")
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = set()
    handle = None
    acquired = False
    try:
        if key not in held:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open("a+b")
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SessionBusy("已有 MCP/CLI 操作持有 play.lock，禁止并行写入") from exc
            acquired = True
            held.add(key)
        yield
    finally:
        if acquired:
            held.remove(key)
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        elif handle is not None:
            handle.close()
        mutex.release()


def clear_world_caches() -> None:
    actions._ANSWERED.clear()
    actions._TAG_REGION.clear()
    observe._costs.clear()


class SessionService:
    SCHEMA = 1

    def __init__(self, bridge: Bridge, directory: str | Path | None = None):
        self.bridge = bridge
        self.directory = Path(directory or runner.LOG_DIR)
        endpoint = hashlib.sha256(bridge.url.encode("utf-8")).hexdigest()[:16]
        self.path = self.directory / "sessions" / f"{endpoint}.json"
        self.lock_path = self.directory / "play.lock"
        self.state: dict[str, Any] | None = None
        self.memory: runner.Memory | None = None
        self._bound_id: str | None = None
        self._expected: tuple[str, str, str, Date] | None = None

    def write(self):
        return writer_lease(self.lock_path)

    @contextmanager
    def expect(self, session_id, generation, tag, date):
        """Pin the next MCP tool to a specific paused campaign and game day."""
        with self.write():
            previous = self._expected
            self._expected = (session_id, generation, tag, date)
            try:
                yield
            finally:
                self._expected = previous

    def _read(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict) or value.get("schema") != self.SCHEMA or not isinstance(value["memory"], dict):
                raise ValueError("unknown schema")
            for key in ("id", "generation", "tag", "last_date"):
                if not isinstance(value[key], str):
                    raise ValueError(key)
            Date.parse(value["last_date"])
            answered = value.get("answered_events", {})
            if not isinstance(answered, dict):
                raise ValueError("answered_events")
            for key, option in answered.items():
                int(key)
                if not isinstance(option, int):
                    raise ValueError("event option")
            return value
        except (ValueError, TypeError, KeyError) as exc:
            raise RecoveryRequired(f"会话文件损坏或版本不兼容：{self.path}；检查后调用 reset_session") from exc

    def _save(self, memory: runner.Memory | None = None) -> None:
        if memory is not None:
            self.memory = memory
        if self.state is None or self.memory is None:
            return
        observed = self.memory.last_observed_date
        if observed and Date.parse(observed) > Date.parse(self.state["last_date"]):
            self.state["last_date"] = observed
        # Exclude telemetry before copying: long runs checkpoint frequently and
        # copying their complete history here would grow quadratically.
        control = {f.name: deepcopy(getattr(self.memory, f.name))
                   for f in fields(runner.Memory) if f.name not in (
                       "history", "fiscal_history", "log", "action_log", "journal_updates", "last_step_result")}
        receipt = self.memory.last_step_result
        if receipt and (self.state.get("operation") == "play" or
                        self.memory.last_observed_date != self.memory.last_step_date):
            # The full candidate ledger can be several MB. Play needs only
            # the completed observation and receipts when resuming the clock.
            receipt = {k: v for k, v in receipt.items() if k not in ("execution_plan", "replans")}
        control["last_step_result"] = deepcopy(receipt)
        self.state["memory"] = control
        self.state["answered_events"] = dict(actions._ANSWERED)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with temp.open("w", encoding="utf-8") as stream:
                json.dump(self.state, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            # Windows readers can hold a transient sharing lock. Preserve
            # atomic replacement and surface persistent permission errors.
            for delay in (0.01, 0.04, 0.1, None):
                try:
                    os.replace(temp, self.path)
                    break
                except PermissionError:
                    if os.name != "nt" or delay is None:
                        raise
                    time.sleep(delay)
        finally:
            temp.unlink(missing_ok=True)

    def _read_binding(self):
        """Check the live identity without updating a session or its caches."""
        gamedata.validate_installed_version()
        health = self.bridge.health()
        if not health.get("ok") or not health.get("pid"):
            raise RecoveryRequired("桥接未就绪或缺少进程标识，未开始自动操作")
        _, country, _, _, date = observe.country(self.bridge)
        tag = country.get("tag")
        if not tag:
            raise RecoveryRequired("未能识别玩家国家，未开始自动操作")
        generation = f"{health['pid']}:{health.get('base', '')}"
        state = self._read()
        if self._expected is not None and (
                not state or (state["id"], generation, tag, date) != self._expected
                or state["generation"] != generation or state["tag"] != tag
                or date < Date.parse(state["last_date"]) or not Clock(self.bridge).paused()):
            raise RecoveryRequired("游戏进程、玩家、日期或会话发生变化，未接管")
        return state, generation, tag, date

    def _bind(self) -> tuple[runner.Memory, Date]:
        state, generation, tag, date = self._read_binding()
        changed = (state is None or state["generation"] != generation or state["tag"] != tag
                   or date < Date.parse(state["last_date"]))
        if changed:
            clear_world_caches()
            state = {"schema": self.SCHEMA, "id": uuid4().hex, "generation": generation,
                     "tag": tag, "last_date": str(date), "memory": {}, "operation": None}
        memory = self._load_memory(state, date)
        self._save()
        return memory, date

    def _load_memory(self, state: dict, date: Date) -> runner.Memory:
        if self._bound_id != state["id"]:
            clear_world_caches()
            self._bound_id = state["id"]
        # Another MCP/CLI process may have answered an event or reset the world.
        # Always replace the process cache from the checkpoint under the lease.
        actions._ANSWERED.clear()
        actions._ANSWERED.update({int(key): int(value)
                                 for key, value in state.get("answered_events", {}).items()})
        valid = {f.name for f in fields(runner.Memory)}
        kwargs = {k: v for k, v in state["memory"].items() if k in valid}
        if "situation" in kwargs:
            kwargs["situation"] = tuple(kwargs["situation"])
        # Preserve pre-refactor retry deadlines when opening an existing session.
        blocked = kwargs.setdefault("blocked", {})
        for pair, until in state["memory"].get("commitment_retry", {}).items():
            blocked.setdefault(f"commit:{pair}", until)
        self.memory = runner.Memory(**kwargs)
        self.state = state
        state["last_date"] = str(date)
        return self.memory

    def _require_ready(self) -> None:
        if (self.state.get("operation") or self.memory.step_in_progress or self.memory.interrupt_in_progress
                or self.memory.unconfirmed):
            raise RecoveryRequired("上次操作未确认完成；先检查游戏实际状态，再调用 reset_session 清除旧运行记忆")

    def control(self) -> dict:
        """Read persisted control without binding to a possibly different world."""
        with self.write():
            return self._read() or {}

    def stabilize_play(self, session_id: str, generation: str, tag: str):
        """Re-pause an owned moving clock after transport loss, never a different game."""
        with self.write():
            state = self.control()
            if ((state.get("id"), state.get("generation"), state.get("tag")) != (session_id, generation, tag)
                    or state.get("operation") != "play" or not state["memory"].get("advance_to")):
                raise RecoveryRequired("没有本战役的在途推进记录，未操作时钟")
            health = self.bridge.health()
            if not health.get("ok") or f"{health.get('pid')}:{health.get('base', '')}" != generation:
                raise RecoveryRequired("不是原游戏进程，未操作时钟")
            _, country, _, _, day = observe.country(self.bridge)
            if country.get("tag") != tag or day < Date.parse(state["last_date"]):
                raise RecoveryRequired("载入了其他国家或进度，未操作时钟")
            Clock(self.bridge).pause()

    def reconcile_draft(self, report: dict, session_id: str, generation: str, tag: str, date: Date) -> str:
        """Migrate a pre-fix interrupted *first* action after a rejected draft pair.

        exec_pair only adds the draft and sets the law. A failure while sending a
        proposal is a different stage, for which an empty list is not proof.
        Require the unique error, no earlier writes and agreement with a fresh
        read of both the preview and all outstanding commitments.
        """
        with self.expect(session_id, generation, tag, date):
            state = self.control()
            if (not state or (state["id"], state["generation"], state["tag"]) != (session_id, generation, tag)
                    or state.get("operation") != "play" or state["last_date"] != str(date)
                    or state["memory"].get("step_in_progress") != str(date)
                    or state["memory"].get("interrupt_in_progress") or state["memory"].get("advance_to")
                    or report.get("start") != str(date) or report.get("end") != str(date)
                    or report.get("actions") != {"law_commitment": {"unknown": 1}}):
                return ""
            error = report.get("stopped", "")
            match = re.search(r"✗ commit:([A-Z0-9]{3}):(law_[a-z0-9_]+) 成对执行失败.*TreatyDraft\.GetSelectedOffers", error)
            if not match or "ExecutionUncertain" not in error or "SendProposal" in error:
                return ""
            partner, law = match.groups()
            world, plan = self.advise()
            if (world.date != date or world.country.get("tag") != tag or self.state["id"] != session_id
                    or not Clock(self.bridge).paused() or not plan.approved or world.commitments):
                return ""
            item = plan.approved[0]
            if item.kind != "law_commitment" or item.key != f"commit:{partner}:{law}":
                return ""
            rejection = actions.ActionResult(False, item.key, "旧版草稿未发送，已复核")
            self.memory.remember(item, rejection, plan.facts.month)
            self.memory.step_in_progress = None
            self._finish()
            return item.key

    def resume_clock(self, session_id: str, generation: str, tag: str, date: Date) -> None:
        """Only release interrupted play outside a monthly or weekly write batch."""
        with self.expect(session_id, generation, tag, date):
            state = self._read()
            if not state or (state["id"], state["generation"], state["tag"]) != (session_id, generation, tag):
                raise RecoveryRequired("当前进程与战役记录不符")
            mem = state["memory"]
            if (state.get("operation") not in (None, "play") or mem.get("step_in_progress")
                    or mem.get("interrupt_in_progress") or mem.get("unconfirmed")):
                raise RecoveryRequired("有未核验的写操作，禁止重放")
            start = Date.parse(state["last_date"])
            limit = Date.parse(mem["advance_to"]) if mem.get("advance_to") else start
            if (date < start or date.months_since(limit) > 0 or limit.months_since(start) > 1
                    or (not mem.get("advance_to") or not state.get("operation")) and date != start):
                raise RecoveryRequired("日期与自动控制进度不符")
            if state.get("operation") or mem.get("advance_to"):
                memory, _ = self._bind()
                # The final read or pause may have failed after reaching the
                # target. Seal that advance before pairing a January save.
                memory.last_observed_date = str(date)
                if date >= limit:
                    memory.advance_to = None
                self._finish()

    def reconcile_pending(self, session_id: str, generation: str, tag: str, date: Date, *,
                          expected_control=None, check_stop=None) -> str:
        """Confirm a lost postcondition without issuing any commands, including toggles.

        A confirmed partial monthly batch is sealed. Do not start a fresh plan
        from a changed state on the same day. The next month's scan will pick
        up any lower-priority intents still needed.
        """
        with self.expect(session_id, generation, tag, date):
            state, *_ = self._read_binding()
            if expected_control is not None and state != expected_control:
                raise RecoveryRequired("待核验的动作或会话凭据发生变化，禁止重放")
            memory = state.get("memory", {})
            receipt = memory.get("unconfirmed")
            if state.get("operation") != "play" or not receipt:
                return ""
            step, interrupt = memory.get("step_in_progress"), memory.get("interrupt_in_progress")
            if (not isinstance(receipt, dict) or not receipt.get("key") or not receipt.get("kind")
                    or not isinstance(receipt.get("args"), dict)
                    or receipt.get("date") != str(date) or receipt.get("tag") != tag
                    or (step, interrupt) not in ((str(date), None), (None, str(date)))
                    or (step and memory.get("advance_to"))
                    or (interrupt and not (memory.get("advance_to") and memory.get("last_step_result")))):
                raise RecoveryRequired("待核验的动作与国家、日期或批次不符，禁止重放")
            try:
                confirmed = readback.confirmed(Coverage(self.bridge), receipt)
                if confirmed and step:
                    snap = observe.snapshot(self.bridge, with_buildings=False)
                    if snap.date != date or snap.country.get("tag") != tag:
                        raise RecoveryRequired("动作核验期间身份变化")
            except ValueError as exc:
                raise BridgeError(f"动作核验读回失败 {exc}") from exc
            # A delayed read may span a reload, clock advance or session change.
            # Only the same complete receipt can be sealed, exactly once.
            current, *_ = self._read_binding()
            if current != state:
                raise RecoveryRequired("动作核验期间会话凭据发生变化，禁止重放")
            if check_stop:
                check_stop()
            if not confirmed:
                return ""
            mem = self._load_memory(current, date)
            key, kind = receipt["key"], receipt["kind"]
            item = Candidate(key, "", Decision(kind, receipt["args"]), 0, str(date))
            month = date.year * 12 + date.month
            result = actions.ActionResult(True, key, "恢复时核对状态，未重新发送")
            mem.remember(item, result, month)
            counts = mem.outcome_counts.get(kind, {})
            if counts.get("unknown"):
                counts["unknown"] -= 1
            mem.tally(result, kind)
            if mem.step_in_progress:
                mem.finish_month(month, kind == "reform_government")
                mem.last_step_date = str(date)
                mem.advance_to = str(date.next_month())
                mem.last_step_result = dict(date=str(date), metrics=runner.metrics(snap), results=[str(result)],
                                            action_results=[dict(id=key, **result.to_dict())], partial=True)
            mem.step_in_progress = mem.interrupt_in_progress = mem.unconfirmed = None
            mem.last_observed_date = str(date)
            self._finish()
            return key

    def restore_control(self, saved: dict) -> None:
        """Pair the verified annual save with its own strategy memory, never a later month's."""
        with self.write():
            check_checkpoint(saved, saved["id"], saved["tag"], saved["last_date"])
            memory = saved["memory"]
            self._bind()
            if self.state["tag"] != saved["tag"] or self.state["last_date"] != saved["last_date"]:
                raise RecoveryRequired("读档后国家或日期与策略断点不一致")
            control = {f.name: memory[f.name] for f in fields(runner.Memory) if f.name in memory}
            self.memory = runner.Memory(**control)
            self.state["id"] = saved["id"]
            actions._ANSWERED.clear()
            actions._ANSWERED.update({int(k): v for k, v in saved.get("answered_events", {}).items()})
            self._save()

    def _begin(self, operation: str) -> None:
        self.state["operation"] = operation
        self._save()

    def _finish(self) -> None:
        self.state["operation"] = None
        self._save()

    def reset(self) -> dict[str, Any]:
        """Explicitly forget control memory after a known load or manual recovery."""
        with self.write():
            self.path.unlink(missing_ok=True)
            self.state = self.memory = None
            self._bound_id = None
            clear_world_caches()
            return {"ok": True, "detail": "已清除自动控制会话；下一次按当前游戏状态建立新会话"}

    def advise(self):
        with self.write():
            memory, _ = self._bind()
            return runner.advise(self.bridge, deepcopy(memory))

    def step(self) -> dict[str, Any]:
        with self.write():
            Clock(self.bridge).pause()
            memory, date = self._bind()
            self._require_ready()
            if memory.last_step_date == str(date) and memory.last_step_result is not None:
                return {**deepcopy(memory.last_step_result), "reused": True}
            if memory.advance_to:
                raise RecoveryRequired("本月决策已完成，请先用 play 续走至月末")
            self._begin("step")
            result = runner.step(self.bridge, memory, checkpoint=self._save)
            self._finish()
            return {**result, "reused": False}

    def play(self, months: int = 12, *, verbose=None, label: str = "", act: bool = True):
        if not isinstance(months, int) or isinstance(months, bool) or not 1 <= months <= 1200:
            raise ValueError("months 必须是 1–1200 的整数")
        with self.write():
            memory, _ = self._bind()
            self._require_ready()
            if not act and memory.advance_to:
                raise RecoveryRequired("上次自动推进尚未走完，禁止切换到对照模式")
            self._begin("play" if act else "baseline")
            # Baselines never change strategy memory or consume its cooldowns.
            active_memory = memory if act else runner.Memory()
            result = runner.play(self.bridge, months, verbose=verbose, label=label,
                                 act=act, mem=active_memory,
                                 checkpoint=self._save if act else None)
            if not result["stopped"].startswith("出错"):
                if not act and result.get("end"):
                    memory.last_observed_date = result["end"]
                self._finish()
            # An incomplete run remains marked, including crashes in weekly actions.
            return result

    def mutation(self, function: Callable):
        """Wrap a manual tool in the same writer and invalidate step deduplication."""
        @wraps(function)
        def wrapped(*args, **kwargs):
            with self.write():
                memory, _ = self._bind()
                self._require_ready()
                if memory.advance_to:
                    raise RecoveryRequired("本月决策已完成，请先用 play 续走至月末")
                memory.last_step_date = None
                memory.last_step_result = None
                self._begin("manual")
                result = function(*args, **kwargs)
                if not isinstance(result, dict) or result.get("status") != "unknown":
                    self._finish()
                return result
        return wrapped
