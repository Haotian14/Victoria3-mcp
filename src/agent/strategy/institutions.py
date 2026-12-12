"""Institution targets constrained by observed levels, legal caps and valid choices.

Reserve pending and newly accepted upgrades together using the country-wide
bureaucracy factor as an estimate. Reductions earn no savings before settlement.
"""

from __future__ import annotations

from math import isfinite

from agent.observe import Snapshot
from agent.strategy.config import Decision, profile


def _number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def pending_bureaucracy(snap: Snapshot, committed_targets: dict[str, int] | None = None) -> float | None:
    """Unfinished upgrades, unioned by institution with this batch's accepted targets.

    The country-wide factor is an estimate for incremental levels, not observed
    per-institution expenditure. Never credit pending reductions before settlement.
    """
    if snap.institution_details is None:
        return None
    if any(name not in snap.institution_details for name in (committed_targets or {})):
        return None
    factor = _number(snap.country.get("institution_level_cost"))
    if factor is None or factor == 0:
        return None
    total = 0
    for name, row in snap.institution_details.items():
        if row.level is None or row.target is None:
            return None
        target = max(row.target, (committed_targets or {}).get(name, row.target))
        total += max(0, target - row.level)
    return total * abs(factor)


def reservation(snap: Snapshot, decision: Decision,
                committed_targets: dict[str, int] | None = None) -> float | None:
    """Estimated additional bureaucracy beyond already accepted target levels."""
    if snap.institution_details is None:
        return None
    name = decision.args.get("institution")
    row = snap.institution_details.get(name)
    factor = _number(snap.country.get("institution_level_cost"))
    target = _number(decision.args.get("level"))
    if row is None or row.level is None or row.target is None or factor is None or factor == 0 or target is None:
        return None
    baseline = max(row.level, row.target, (committed_targets or {}).get(name, row.target))
    return max(0, target - baseline) * abs(factor)


def action_block(snap: Snapshot, decision: Decision, reserved_bureaucracy: float = 0,
                 committed_targets: dict[str, int] | None = None) -> str:
    """Validate live institution state and reserve all unfinished upgrades together."""
    if snap.institution_details is None:
        return "机构等级明细未知"
    row = snap.institution_details.get(decision.args.get("institution"))
    target = _number(decision.args.get("level"))
    if row is None:
        return "机构尚未解锁或观测不完整"
    if target is None or target < 0 or not target.is_integer():
        return "机构目标等级无效"
    if row.level is None or row.target is None or row.max_level is None or row.available_levels is None:
        return "机构等级或可用性未知"
    if target == row.target:
        return "机构已达到或正在调整至目标等级"
    if target > row.max_level or int(target) not in row.available_levels:
        return "机构目标等级当前不可用"
    if target <= max(row.level, row.target):
        return ""  # reductions do not create a new liability or credit immediate savings
    additional = reservation(snap, decision, committed_targets)
    pending = pending_bureaucracy(snap, committed_targets)
    bureaucracy = _number(snap.country.get("bureaucracy"))
    reserved = _number(reserved_bureaucracy)
    buffer = float(profile(snap).get("institution_bureaucracy_buffer", 500))
    if additional is None or pending is None or bureaucracy is None or reserved is None or reserved < 0:
        return "机构新增官僚成本未知"
    if bureaucracy - pending - reserved - additional < buffer:
        return "机构共同官僚预算不足（已含在途升级与缓冲）"
    return ""


def candidates(snap: Snapshot, *, facts=None) -> list[Decision]:
    prof = profile(snap)
    spec = dict(prof.get("institutions") or {})
    gate = prof.get("institution_gate") or {}
    waste = facts.tax_waste if facts else snap.country.get("tax_waste")
    balance = snap.country.get("balance") or 0.0
    out: list[Decision] = []
    max_waste = float(gate.get("max_tax_waste", 0.05))
    if waste is None or waste > max_waste:
        return out                               # 每级机构约 3,500–3,900 官僚：先补行政机构
    if gate.get("require_positive_balance", True) and balance <= 0:
        return out                               # 结余为负先别加机构负担
    for name, level in spec.items():
        if name.startswith("_"):
            continue
        if snap.institutions is not None and name not in snap.institutions:
            continue                             # 还没解锁（如学校法未过时的教育机构）
        d = Decision("set_institution", {"institution": name, "level": int(level)},
                     f"机构「{name}」投入 → {level}（税收浪费 {waste:.0%}）")
        if snap.institution_details is not None:
            d.args["estimated_bureaucracy_cost"] = reservation(snap, d)
        out.append(d)
    return out
