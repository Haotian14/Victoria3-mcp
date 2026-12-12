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
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from agent import actions, gamedata, observe, runner
from agent.bridge import Bridge
from agent.game import Clock, Date


class SessionBusy(RuntimeError):
    pass


class RecoveryRequired(RuntimeError):
    pass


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

    def write(self):
        return writer_lease(self.lock_path)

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
                   for f in fields(runner.Memory) if f.name not in ("history", "fiscal_history", "log")}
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

    def _bind(self) -> tuple[runner.Memory, Date]:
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
        changed = (state is None or state["generation"] != generation or state["tag"] != tag
                   or date < Date.parse(state["last_date"]))
        if changed:
            clear_world_caches()
            state = {"schema": self.SCHEMA, "id": uuid4().hex, "generation": generation,
                     "tag": tag, "last_date": str(date), "memory": {}, "operation": None}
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
        self._save()
        return self.memory, date

    def _require_ready(self) -> None:
        if self.state.get("operation") or self.memory.step_in_progress:
            raise RecoveryRequired("上次操作未确认完成；先检查游戏实际状态，再调用 reset_session 清除旧运行记忆")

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
                memory.last_step_date = None
                memory.last_step_result = None
                self._begin("manual")
                result = function(*args, **kwargs)
                if not isinstance(result, dict) or result.get("status") != "unknown":
                    self._finish()
                return result
        return wrapped
