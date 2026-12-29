"""Append-only campaign journals. A disk restore retires byte ranges, never files."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import json
import os
from pathlib import Path
import time

from agent.game import Date

_REPLAY = ContextVar("campaign_replay", default=None)


@contextmanager
def capture_decision(folder):
    """Only the campaign holding the write lease may elect a replay destination."""
    receipt = {}
    token = _REPLAY.set((folder, receipt))
    try:
        yield receipt
    finally:
        _REPLAY.reset(token)


def record_decision(world, memory, plan, journal_ids):
    """Store annual planning inputs and the first full observation of a new case."""
    target = _REPLAY.get()
    if target is None or plan.interrupt:
        return
    folder, receipt = target
    previous = memory.previous or {}
    if (receipt or (world.date.month != 1 and previous
                    and not set(journal_ids).difference(previous.get("journal_ids", ())))):
        return
    try:
        from agent.replay import record
        receipt["replay"] = record(folder, world, memory, plan)
    except Exception as exc:
        # Optional diagnostics are not part of the game transaction.
        receipt["replay_error"] = f"{type(exc).__name__}: {exc}"


def append_jsonl(path, row):
    """Separate a crashed writer's partial last line from the next valid record."""
    payload = json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    with Path(path).open("a+b") as out:
        if out.seek(0, os.SEEK_END):
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                payload = b"\n" + payload
        out.write(payload)


def _complete_end(path):
    """Only a newline-terminated record can be included in a checkpoint."""
    if not path.exists():
        return 0
    with path.open("rb") as f:
        pos = f.seek(0, os.SEEK_END)
        while pos:
            size = min(4096, pos)
            pos -= size
            f.seek(pos)
            index = f.read(size).rfind(b"\n")
            if index >= 0:
                return pos + index + 1
    return 0


def _boundary(f, offset, end):
    if type(offset) is not int or not 0 <= offset <= end:
        return False
    if not offset:
        return True
    f.seek(offset - 1)
    return f.read(1) == b"\n"


def _active_rows(path, state, stream):
    """Yield (physical end offset, raw row), coalescing repeated/overlapping rollbacks."""
    if stream not in ("months", "fiscal"):
        raise ValueError("未知战役日志类型")
    spans = []
    for restore in (state or {}).get("restores", []):
        if error := restore.get("log_errors", {}).get(stream):
            raise ValueError(f"{stream} 读档前后的样本无法区分，{error}")
        if stream in restore:
            span = restore[stream]
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                raise ValueError(f"{stream} 日志回退区间格式错误")
            spans.append(tuple(span))
    path = Path(path)
    if not path.exists():
        if any(lo or hi for lo, hi in spans):
            raise ValueError(f"{stream} 日志已缺失，无法核对回退区间")
        return
    with path.open("rb") as f:
        end = f.seek(0, os.SEEK_END)
        for lo, hi in spans:
            if not _boundary(f, lo, end) or not _boundary(f, hi, end) or lo > hi:
                raise ValueError(f"{stream} 日志回退区间越界或切断一行")
        pos = 0
        f.seek(pos)
        for lo, hi in [*sorted(spans), (end, end)]:
            while pos < lo:
                raw = f.readline(lo - pos)
                if not raw:
                    raise ValueError(f"{stream} 日志在读取时被截断")
                pos += len(raw)
                yield pos, raw
            if hi > pos:
                pos = f.seek(hi)


def active_log_lines(path, state=None, *, stream="months"):
    """Return raw bytes for this timeline. Filter shared fiscal rows by label afterwards."""
    for _, raw in _active_rows(path, state, stream):
        yield raw


def log_join(state, previous, current):
    """The clock may pause on Jan 2 while the paired save was written on Jan 1."""
    if not state.get("restores") or not previous or not current:
        return False
    live, disk = Date.parse(str(previous)), Date.parse(str(current))
    return (live > disk and disk.month == disk.day == 1 and live.months_since(disk) == 0
            and any(item.get("live_date") == str(live) and item.get("game_date") == str(disk)
                    for item in state["restores"]))


_COUNTERS = ("readback_recoveries", "snapshot_retries", "recovered_endpoints")


def _paths(folder, logs):
    return {"months": folder / "months.jsonl", "fiscal": logs / "fiscal.jsonl"}


def _counts(state):
    return dict(outcomes=deepcopy(state.get("outcomes") or {}),
                reconciled_count=len(state.get("reconciled") or []),
                **{k: state.get(k, 0) for k in _COUNTERS})


def checkpoint_history(folder, logs, state):
    offsets = {}
    for stream, path in _paths(folder, logs).items():
        try:
            offsets[stream] = _complete_end(path)
        except OSError:
            # A log outage must not invalidate a verified disk/control pair.
            offsets[stream] = None
    return dict(log_offsets=offsets, log_counts=_counts(state), live_date=state["date"])


def _legacy_cut(path, state, stream, day):
    """Migrate only an unambiguous legacy boundary. Never select a replay by date alone."""
    if day == state["first"] or not path.exists():
        return 0
    ends = []
    for pos, line in _active_rows(path, state, stream):
        if not line.endswith(b"\n") or not line.strip():
            continue
        row = json.loads(line)
        if stream == "months":
            match = row.get("end") == day and Date.parse(day).months_since(Date.parse(row["start"])) == 1
        else:
            match = row.get("label") == state["label"] and row.get("date") == day and row.get("cadence") == "final"
        if match:
            ends.append(pos)
    if len(ends) != 1:
        raise ValueError(f"旧断点 {day} 对应 {len(ends)} 个日志端点")
    return ends[0]


def _legacy_counts(path, state, cutoff, day):
    counts = {k: 0 for k in _COUNTERS}
    outcomes = Counter()
    for pos, raw in _active_rows(path, state, "months"):
        if pos > cutoff:
            break
        row = json.loads(raw)
        for values in (row.get("actions") or {}).values():
            outcomes.update(values)
        counts["readback_recoveries"] += sum(1 for r in row.get("receipts") or [] if r.get("recovered"))
        counts["snapshot_retries"] += row.get("snapshot_retries", 0)
        counts["recovered_endpoints"] += int(bool(row.get("endpoint_recovered")))
    counts["outcomes"] = dict(outcomes)
    counts["reconciled_count"] = sum(Date.parse(r["date"]) < Date.parse(day)
                                     for r in state.get("reconciled", []))
    return counts


def restore_history(folder, logs, state, checkpoint):
    """Commit alongside the new status after the paired save has actually loaded."""
    day = checkpoint["game_date"]
    live = checkpoint.get("live_date") or (checkpoint.get("signature") or {}).get("date") or day
    restore = dict(save=checkpoint["save"], game_date=day, live_date=live, from_date=state["date"],
                   restored_at=time.time(), previous_counts=_counts(state))
    paths = _paths(folder, logs)
    errors = {}
    for stream, path in paths.items():
        try:
            eof = _complete_end(path)
            offset = (checkpoint.get("log_offsets") or {}).get(stream)
            if offset is None:
                offset = _legacy_cut(path, state, stream, live)
            if offset or eof:
                with path.open("rb") as handle:
                    if not _boundary(handle, offset, eof):
                        raise ValueError(f"{stream} 日志与断点偏移不符")
            restore[stream] = [offset, eof]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors[stream] = str(exc)
    try:
        counts = checkpoint.get("log_counts") or _legacy_counts(paths["months"], state, restore["months"][0], day)
        n = counts["reconciled_count"]
        if len(state.get("reconciled") or []) > n:
            restore["superseded_reconciled"] = state["reconciled"][n:]
            state["reconciled"] = state["reconciled"][:n]
        state.update(outcomes=deepcopy(counts["outcomes"]), **{k: counts.get(k, 0) for k in _COUNTERS})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.setdefault("months", str(exc))
        # Never present discarded actions as part of the replayed campaign.
        # The previous totals remain available in this restore receipt.
        restore["superseded_reconciled"] = state.pop("reconciled", [])
        state.update(outcomes={}, outcomes_since=day, **{k: 0 for k in _COUNTERS})
    if errors:
        restore["log_errors"] = errors
    state.setdefault("restores", []).append(restore)
    return restore
