"""Institution targets constrained by observed levels, legal caps and valid choices.

Reserve pending and newly accepted upgrades together using the country-wide
bureaucracy factor as an estimate. Reductions earn no savings before settlement.
"""

from __future__ import annotations

from math import isfinite

from agent.observe import Snapshot
from agent.strategy.config import Decision, profile


SCHOOLS = "law_public_schools"
HEALTH = "law_public_health_insurance"
SERVICES = {SCHOOLS: ("lawgroup_education_system", ("教育", "Education")),
            HEALTH: ("lawgroup_health_system", ("卫生系统", "Health System"))}


def _number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def level_cost(snap, name=None):
    """Price one level. School amendments can increase the displayed base cost.

    1921.1: two idle levels, base 5,217 each but 10,694.27 in actual upkeep.
    Charge any unexplained excess to education, the service with positive cost
    modifiers in 1.15.3. Do not count discounts as spare capacity.
    """
    factor = _number(snap.country.get("institution_level_cost"))
    if not factor:
        return None
    base = abs(factor)
    details = snap.institution_details or {}
    current = _number(snap.country.get("institutions"))
    if (name in SERVICES[SCHOOLS][1] and name in details and details[name].level and current is not None
            and all(r.level is not None and r.changing is False for r in details.values())):
        excess = abs(current) - base * sum(r.level for r in details.values())
        return base + max(0., excess) / details[name].level
    return base


def pending_bureaucracy(snap: Snapshot, committed_targets: dict[str, int] | None = None) -> float | None:
    """Unfinished upgrades, unioned by institution with this batch's accepted targets.

    The country-wide factor is an estimate for incremental levels, not observed
    per-institution expenditure. Never credit pending reductions before settlement.
    """
    if snap.institution_details is None:
        return None
    if any(name not in snap.institution_details for name in (committed_targets or {})):
        return None
    if level_cost(snap) is None:
        return None
    total = 0
    for name, row in snap.institution_details.items():
        if row.level is None or row.target is None:
            return None
        target = max(row.target, (committed_targets or {}).get(name, row.target))
        total += max(0, target - row.level) * level_cost(snap, name)
    return total


def reservation(snap: Snapshot, decision: Decision,
                committed_targets: dict[str, int] | None = None) -> float | None:
    """Estimated additional bureaucracy beyond already accepted target levels."""
    if snap.institution_details is None:
        return None
    name = decision.args.get("institution")
    row = snap.institution_details.get(name)
    factor = level_cost(snap, name)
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
    if row.satisfies(int(target)) or target == row.target:
        return "机构已达到或正在调整至目标等级"
    if (profile(snap).get("institution_development") and any(row.name in names for _, names in SERVICES.values())
            and target != row.level + 1):
        return "教育或医疗仅按当前投入逐级增加"
    if (row.changing is True or (row.target == 0 and row.level == target)
            or (row.level > 0 and target > row.level
                and (row.changing is not False or row.target not in (0, row.level)))):
        return "机构仍在调整或空闲读数不完整，等待复核"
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


def service_need(snap, law):
    """Rank only like-for-like service opportunities in units of one level.

    Public schools give 12.5 points of education access, not an instant rise
    in literacy. Public insurance gives 0.5 SoL per level. Below 40% literacy
    the recognition journal also loses a monthly source of progress.
    """
    policy = profile(snap).get("institution_development")
    if not policy or law not in SERVICES:
        return (False, 0.)
    if law == SCHOOLS:
        literacy = _number(snap.country.get("literacy"))
        if literacy is not None and 0 <= literacy <= 1:
            rank = str(snap.country.get("rank_name") or "").lower()
            recognition = ("je_earn_recognition" in (snap.journal_keys or ())
                           or "未受认可" in rank or "unrecognized" in rank)
            return (recognition and literacy < .4, max(0., policy["literacy_goal"] - literacy) / .125)
    else:
        sol = _number(snap.country.get("sol"))
        if sol is not None and sol > 0:
            return (False, max(0., policy["health_sol_goal"] - sol) / .5)
    return (False, 0.)


def _upgrade(snap, law):
    """A legal cap permits preparation. A live selectable level permits execution."""
    group, aliases = SERVICES[law]
    current = snap.laws.get(group)
    rows = [r for name, r in (snap.institution_details or {}).items() if name in aliases]
    if len(rows) != 1 or not current or current.key != law:
        return None
    row = rows[0]
    limit = profile(snap)["institution_development"]["education_max_level" if law == SCHOOLS else "health_max_level"]
    if (row.level is None or row.max_level is None or not 1 <= row.level < min(limit, row.max_level)
            or row.changing is not False or row.target not in (0, row.level) or row.available_levels is None):
        return None
    return row


def preparation(snap, facts, previous):
    """Prepare just one politically attainable first level or one active service step.

    Use the existing reform memory for a temporarily hidden proposal. It never
    overrides a fresh legal observation or authorizes enactment or investment.
    """
    from agent.strategy import administration, petitions, politics
    from agent.strategy.facts import NO_INSTITUTION

    spec = profile(snap)
    if (not spec.get("institution_development") or facts.reform_basis or not level_cost(snap)
            or not administration.service_surplus(snap, facts)):
        return None
    members = tuple(sorted(i.name for i in snap.igs if i.in_gov))
    if facts.enacting:
        # A bill already opening a service has its full mandatory reserve in
        # facts.bureaucracy_target. Never stack elective growth on this bill.
        basis = previous.get("reform_basis")
        if facts.enacting in SERVICES or not isinstance(basis, (list, tuple)) or len(basis) != 3:
            return None
        key, observed, prior_members = basis
        if (key not in SERVICES or type(observed) is not int
                or not 0 < facts.month - observed <= spec.get("reform_planning_months", 0)
                or not isinstance(prior_members, (tuple, list)) or tuple(prior_members) != members):
            return None
        current = snap.laws.get(SERVICES[key][0])
        if current and current.key in NO_INSTITUTION and service_need(snap, key)[1]:
            return (key, observed, members), level_cost(snap)
        return None
    requests = {key for _, key in petitions.targets(snap.journal, ())}
    active = {row.key for row in snap.laws.values()}
    requests.update(row["law"] for row in snap.commitments if row["law"] not in active)
    agenda = politics.policy_laws(snap)
    eligible = [o.key for o in snap.options if o.key in SERVICES and o.key in agenda
                and (not requests or o.key in requests) and o.group in snap.laws
                and snap.laws[o.group].key in NO_INSTITUTION and politics.practical_reform(snap, o)
                and (o.key in requests or service_need(snap, o.key)[1])]
    if eligible and (_number(snap.country.get("legitimacy")) or 0) >= 25:
        law = max(eligible, key=lambda key: service_need(snap, key))
        return (law, facts.month, members), level_cost(snap)
    if requests or any(r.get("key") in petitions.ENTRIES and r.get("active") is not False
                       for r in snap.journal.get("journal_entries", ())):
        return None
    # A funded first level takes priority over raising another service.
    for law in sorted(SERVICES, key=lambda key: service_need(snap, key), reverse=True):
        row = _upgrade(snap, law)
        if row and service_need(snap, law)[1]:
            cost = level_cost(snap, row.name)
            # A level unaffordable today often has IsValid=0. Once the
            # reserve is funded an unavailable button is no reason to build.
            if (row.level + 1 in row.available_levels or
                    snap.country["bureaucracy"] < cost + spec["institution_bureaucracy_buffer"]):
                return (law, facts.month, members), cost
    return None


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
    if prof.get("institution_development"):
        if not facts or not facts.reform_basis or facts.enacting:
            return []
        law = facts.reform_basis[0]
        if law not in SERVICES:
            return []
        row = _upgrade(snap, law)
        if not row:
            return []
        target = row.level + 1
        d = Decision("set_institution", dict(institution=row.name, level=target),
                     f"机构「{row.name}」投入 {row.level} → {target}，税收浪费 {waste:.1%}，"
                     f"预留官僚 {facts.reform_target:,.0f}（含缓冲）")
        if action_block(snap, d):
            return []
        d.args["estimated_bureaucracy_cost"] = reservation(snap, d)
        return [d]
    for name, level in spec.items():
        if name.startswith("_"):
            continue
        if snap.institutions is not None and name not in snap.institutions:
            continue                             # 还没解锁（如学校法未过时的教育机构）
        existing = (snap.institution_details or {}).get(name)
        # The country profile is a service floor. A school law can start
        # already funded at level one. Never lower a better existing service.
        if existing and (existing.changing is True
                         or existing.level is not None and existing.level >= int(level)
                         or existing.target is not None and existing.target >= int(level)):
            continue
        d = Decision("set_institution", {"institution": name, "level": int(level)},
                     f"机构「{name}」投入 → {level}（税收浪费 {waste:.0%}）")
        if snap.institution_details is not None:
            d.args["estimated_bureaucracy_cost"] = reservation(snap, d)
        out.append(d)
    return out
