"""公司：有空槽时按偏好列表创建可用的基础工业公司。"""

from __future__ import annotations

from agent.observe import Snapshot
from agent.strategy.config import Decision, profile

PREFERRED = (
    "company_basic_textiles",
    "company_basic_paper",
    "company_basic_steel",
    "company_basic_home_goods",
    "company_basic_food",
    "company_basic_metalworks",
    "company_basic_forestry",
    "company_basic_metal_mining",
)


def candidates(snap: Snapshot) -> list[Decision]:
    if snap.companies is None:
        return []
    spec = profile(snap).get("companies") or {}
    max_per_month = int(spec.get("max_per_month", 1))
    slots = int(snap.country.get("max_companies") or 0) - int(snap.country.get("num_companies") or 0)
    if slots <= 0:
        return []
    existing = set(snap.companies.existing)
    available = [k for k in snap.companies.available if k not in existing]
    preferred = list(spec.get("preferred") or PREFERRED)
    out: list[Decision] = []
    for key in preferred:
        if key not in available:
            continue
        out.append(Decision("company", {"key": key, "create": True},
                            f"创建公司 {key}（空槽 {slots}）",
                            score=float(max_per_month - len(out))))
        if len(out) >= max_per_month:
            break
    return out
