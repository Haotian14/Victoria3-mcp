"""Offline policy snapshots. Reconstruct known observation rows, never a live session."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import date as calendar_date
from functools import lru_cache
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
from uuid import uuid4
import zlib

from agent import gamedata, observe
from agent.game import Date
from agent.memory import Memory
from agent.strategy import plan as planner
from agent.strategy.config import cfg

VERSION = 1
_FILE = re.compile(r"replay-(\d{3,4}\.\d{1,2}\.\d{1,2})-[0-9a-f]{16}\.json\.gz")
_LIMIT = 128 * 1024 * 1024
_EXCLUDED = {"path", "probe_path", "action_log", "last_step_result", "unconfirmed", "fiscal_history"}
_ROWS = (observe.WorldSnapshot, observe.StateRow, observe.BuildingRow, observe.IGRow,
         observe.LawRow, observe.LawOption, observe.CompanyInfo, observe.InstitutionRow)
_MEMORY = ("pm_offset", "diplo_offset", "blocked", "law_stall", "enacting", "last_tax_change",
           "startup_subsidies", "failures", "previous", "journal")
_PRIOR = ("date", "sol", "radicals", "goods", "construction_funding", "reform_basis", "decrees")
_JOURNAL = ("date", "sequence", "active", "boxer_monitor", "boxer_outcome")
# Additive observations introduced during v1. Absence means unknown,
# especially for a pending embassy request or an institution transition.
_V1_DEFAULTS = {observe.WorldSnapshot: {"embassy_requests": None, "private_queue": None,
                                        "commander_recruitment": None},
                observe.InstitutionRow: {"changing": None},
                observe.IGRow: {"party": None, "insurrectionary": None},
                observe.StateRow: {"tax_capacity_mult": None}}


@lru_cache(maxsize=len(_ROWS))
def _keys(cls):
    return tuple(f.name for f in fields(cls) if f.name != "path")


def _plain(value):
    """Keep observation order: insertion order breaks ties in some policies."""
    if value is None or type(value) in (bool, int, float, str):
        return value
    if type(value) is Date:
        return str(value)
    if type(value) in _ROWS:
        return {key: _plain(getattr(value, key)) for key in _keys(type(value))}
    if isinstance(value, Mapping):
        if not all(type(k) is str for k in value):
            raise ValueError("回放只支持文本字段名")
        return {k: _plain(v) for k, v in value.items() if k not in _EXCLUDED}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)) and all(type(v) is str for v in value):
        return sorted(value)
    raise TypeError(f"不支持的回放数据类型 {type(value).__name__}")


def _memory(world, memory):
    # Match prepare()'s legacy fallback, but retain only one observation and
    # only its policy inputs. Closed journal cases and execution logs stay out.
    previous = memory.previous or next((r for r in reversed(memory.history)
                                        if r.get("date") != str(world.date)), {})
    result = {k: getattr(memory, k) for k in _MEMORY}
    result["previous"] = {k: previous[k] for k in _PRIOR if k in previous}
    result["journal"] = {k: memory.journal[k] for k in _JOURNAL if k != "boxer_outcome" and k in memory.journal}
    from agent.strategy.journal_crises import closed_boxer
    if outcome := closed_boxer(memory.journal):
        result["journal"]["boxer_outcome"] = outcome
    return _plain(result)


def _json(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _strategy_hash():
    # Hash the configuration actually loaded, including a campaign override.
    return hashlib.sha256(_json(cfg())).hexdigest()


def summarize(plan):
    """Compact original decisions and funding, excluding the full rejection tree."""
    ledger = plan.ledger
    budget = dict(ledger.get("totals", {}))
    for k in ("projected_balance", "projected_runway", "pending_weekly", "pending_bureaucracy",
              "bureaucracy_target", "innovation_gap"):
        if k in ledger:
            budget[k] = ledger[k]
    construction = ledger.get("construction", {})
    for k in ("capacity", "unit_cost", "billed", "incremental_material", "queued_upkeep",
              "reserved_private", "held_for_reserve"):
        if k in construction:
            budget[k] = construction[k]
    for key, value in (construction.get("funding") or {}).items():
        budget["funding." + key] = value
    approved = [dict(id=i.key, kind=i.kind, args=i.args, why=i.decision.why, priority=i.priority,
                     cost=vars(i.cost), source=i.source) for i in plan.approved]
    return _plain(dict(approved=approved, budget=budget, interrupt=plan.interrupt))


def record(folder: Path, world: observe.WorldSnapshot, memory: Memory, plan: planner.ExecutionPlan) -> dict:
    """Return a receipt only after the complete, unique gzip has been flushed."""
    if type(world) is not observe.WorldSnapshot or type(memory) is not Memory or type(plan) is not planner.ExecutionPlan:
        raise TypeError("需要 WorldSnapshot、决策前的 Memory 和 ExecutionPlan")
    if type(world.date) is not Date:
        raise TypeError("快照需要游戏日期")
    calendar_date(world.date.year, world.date.month, world.date.day)
    folder = Path(folder)
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("不能在重定向的战役目录保存回放")
    day, tag = str(world.date), world.country.get("tag")
    payload = dict(version=VERSION, label=folder.name, game_version=gamedata.get().version,
                   strategy_sha256=_strategy_hash(), world=_plain(world),
                   memory=_memory(world, memory), plan=summarize(plan))
    raw = _json(payload)
    if len(raw) > _LIMIT:
        raise ValueError("决策快照超过回放大小上限")
    packed = gzip.compress(raw, compresslevel=4, mtime=0)
    file = f"replay-{day}-{uuid4().hex[:16]}.json.gz"
    if not _FILE.fullmatch(file) or len(packed) > _LIMIT:
        raise ValueError("回放日期或压缩文件大小无效")
    folder.mkdir(parents=True, exist_ok=True)
    # No existing replay can be clobbered by a retry or same-date disk restore.
    with (folder / file).open("xb") as stream:
        stream.write(packed)
        stream.flush()
        os.fsync(stream.fileno())
    return dict(file=file, version=VERSION, sha256=hashlib.sha256(packed).hexdigest(), date=day, tag=tag)


def _check_fields(raw, keys, label):
    if not isinstance(raw, dict) or raw.keys() != set(keys):
        raise ValueError(f"回放的 {label} 字段不完整或不兼容")


def _finite(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("回放含非有限数值")
    return value


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("回放含重复字段")
    if data.keys() & _EXCLUDED:
        raise ValueError("回放含临时界面路径或控制器执行记录")
    return data


def _row(cls, raw):
    # The caller supplies a fixed local class. No name in the file ever
    # selects a constructor. Never infer missing wages, tax or employment.
    values = {**_V1_DEFAULTS.get(cls, {}), **raw}
    _check_fields(values, _keys(cls), cls.__name__)
    if cls in (observe.BuildingRow, observe.LawRow, observe.LawOption):
        values["path"] = []
    if cls is observe.StateRow:
        values["buildings"] = {k: _row(observe.BuildingRow, v) for k, v in raw["buildings"].items()}
        if any(k != b.key for k, b in values["buildings"].items()):
            raise ValueError("回放的州内建筑标识不一致")
    return cls(**values)


def _world(raw):
    raw = {**_V1_DEFAULTS[observe.WorldSnapshot], **raw}
    _check_fields(raw, _keys(observe.WorldSnapshot), "WorldSnapshot")
    values = dict(raw)
    day = Date.parse(raw["date"])
    calendar_date(day.year, day.month, day.day)
    values["date"] = day
    for k, cls in (("states", observe.StateRow), ("igs", observe.IGRow), ("options", observe.LawOption)):
        values[k] = [_row(cls, entry) for entry in raw[k]]
    for k, cls in (("laws", observe.LawRow), ("institution_details", observe.InstitutionRow)):
        if raw[k] is not None:
            values[k] = {name: _row(cls, v) for name, v in raw[k].items()}
    if raw["companies"] is not None:
        values["companies"] = _row(observe.CompanyInfo, raw["companies"])
    for k in ("taxed_goods", "journal_keys", "researched"):
        if raw[k] is not None:
            if not isinstance(raw[k], list) or not all(type(v) is str for v in raw[k]):
                raise ValueError(f"回放的 {k} 集合无效")
            values[k] = frozenset(raw[k])
    return observe.WorldSnapshot(**values)


@dataclass(frozen=True)
class Replay:
    world: observe.WorldSnapshot
    memory: Memory
    original: dict
    strategy_sha256: str
    game_version: str


def load(folder: Path, receipt: dict) -> Replay:
    """Verify the campaign receipt before decoding the bounded local snapshot."""
    folder = Path(folder)
    if not isinstance(receipt, dict) or type(receipt.get("version")) is not int or receipt["version"] != VERSION:
        raise ValueError("不支持的回放版本")
    name = receipt.get("file")
    match = _FILE.fullmatch(name) if isinstance(name, str) else None
    if not match or match[1] != receipt.get("date"):
        raise ValueError("回放文件名或日期无效")
    path = folder / name
    if (folder.is_symlink() or folder.is_junction() or path.is_symlink()
            or path.resolve().parent != folder.resolve() or not path.is_file()):
        raise ValueError(f"回放文件不存在或不在本战役目录 {name}")
    with path.open("rb") as stream:
        packed = stream.read(_LIMIT + 1)
    if len(packed) > _LIMIT or hashlib.sha256(packed).hexdigest() != receipt.get("sha256"):
        raise ValueError(f"回放文件 SHA-256 校验失败或超过大小限制 {name}")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
            data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError("解压后的回放文件过大")
        raw = json.loads(data, object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite)
        _check_fields(raw, ("version", "label", "game_version", "strategy_sha256", "world", "memory", "plan"),
                      "顶层")
        if type(raw["version"]) is not int or raw["version"] != VERSION or raw["label"] != folder.name:
            raise ValueError("回放版本或战役不匹配")
        if raw["game_version"] != gamedata.get().version:
            raise ValueError("回放与当前静态游戏数据版本不匹配")
        if not re.fullmatch("[a-f0-9]{64}", raw["strategy_sha256"]):
            raise ValueError("原策略配置摘要无效")
        _check_fields(raw["memory"], _MEMORY, "Memory")
        if any(type(raw["memory"][k]) is not int for k in ("pm_offset", "diplo_offset", "law_stall")):
            raise ValueError("回放的月度游标无效")
        for key in ("previous", "journal", "blocked", "failures", "startup_subsidies"):
            if not isinstance(raw["memory"][key], dict):
                raise ValueError(f"回放的记忆字段 {key} 无效")
        if set(raw["memory"]["previous"]) - set(_PRIOR) or set(raw["memory"]["journal"]) - set(_JOURNAL):
            raise ValueError("回放含多余的控制记忆")
        _check_fields(raw["plan"], ("approved", "budget", "interrupt"), "计划")
        if not isinstance(raw["plan"]["approved"], list) or not isinstance(raw["plan"]["budget"], dict):
            raise ValueError("回放的决策或预算格式不正确")
        for item in raw["plan"]["approved"]:
            _check_fields(item, ("id", "kind", "args", "why", "cost", "priority", "source"), "获批动作")
            if not isinstance(item["id"], str) or not isinstance(item["args"], dict):
                raise ValueError("回放的动作标识或参数无效")
        world = _world(raw["world"])
        if str(world.date) != receipt["date"] or world.country.get("tag") != receipt.get("tag"):
            raise ValueError("回放日期或国家与月度记录不一致")
        return Replay(world, Memory(**raw["memory"]), raw["plan"], raw["strategy_sha256"], raw["game_version"])
    except (TypeError, AttributeError, KeyError, EOFError, OSError, zlib.error, RecursionError) as exc:
        raise ValueError(f"回放数据无法读取 {name} ({type(exc).__name__})") from exc


def _numbered(actions):
    counts = Counter()
    result = {}
    for item in actions:
        counts[item["id"]] += 1
        result[item["id"], counts[item["id"]]] = item
    return result


def compare(sample: Replay) -> dict:
    """Pure monthly decision pass. No controller, bridge or executor is created."""
    plan = planner.prepare(gamedata.get(), sample.world, sample.memory)
    now = summarize(plan)
    old = sample.original
    before, after = _numbered(old["approved"]), _numbered(now["approved"])
    rejected = {r.candidate.key: dict(code=r.code, reason=r.reason) for r in plan.rejected}
    added = [v for k, v in after.items() if k not in before]
    removed = [dict(v, rejection=rejected.get(v["id"])) for k, v in before.items() if k not in after]
    changed = [dict(id=v["id"], before=before[k], after=v,
                    fields=[key for key in v if before[k].get(key) != v[key]])
               for k, v in after.items() if k in before and before[k] != v]
    common_before = [k for k in before if k in after]
    common_after = [k for k in after if k in before]
    order_changed = common_before != common_after
    budget = {}
    for key in sorted(old["budget"].keys() | now["budget"].keys()):
        a, b = old["budget"].get(key), now["budget"].get(key)
        numeric = all(type(v) in (int, float) for v in (a, b))
        if numeric and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-8):
            continue
        if a != b or (key in old["budget"]) != (key in now["budget"]):
            budget[key] = dict(before=a, after=b, delta=b - a if numeric else None)
    interrupt_changed = old["interrupt"] != now["interrupt"]
    return dict(date=str(sample.world.date), tag=sample.world.country.get("tag"), game_version=sample.game_version,
                config_changed=sample.strategy_sha256 != _strategy_hash(),
                identical=not (added or removed or changed or order_changed or budget or interrupt_changed),
                before_count=len(before), after_count=len(after), added=added, removed=removed, changed=changed,
                order_changed=order_changed, budget=budget, interrupt=[old["interrupt"], now["interrupt"]],
                original=old, current=now)
