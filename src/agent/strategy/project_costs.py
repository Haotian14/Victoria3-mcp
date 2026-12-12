"""Explicit estimates of a new building's direct government running cost.

These are reservations, not forecasts of GDP, tax revenue or net investment
returns. Snapshot does not contain current PMs, ownership shares, throughput or
military-unit upkeep. Missing observations must therefore remain distinguishable
from a known zero cost. All amounts are per new building level and per week.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median
from typing import Any

from agent.gamedata import GameData
from agent.observe import Snapshot
from agent.strategy import economy
from agent.strategy.config import Decision, cfg


@dataclass(frozen=True)
class ProjectCost:
    operating_weekly: float | None
    construction_points: float | None
    source: str


# The extracted buildings table has group IDs, but no financing/category metadata.
# Do not infer financing from whether a PM happens to produce a saleable good.
COMMERCIAL_GROUPS = frozenset({
    "bg_agriculture", "bg_arts", "bg_fishing", "bg_gold_fields", "bg_heavy_industry",
    "bg_light_industry", "bg_logging", "bg_military_industry", "bg_mining",
    "bg_oil_extraction", "bg_plantations", "bg_power", "bg_ranching", "bg_rubber",
    "bg_service", "bg_ship_construction", "bg_staple_crops", "bg_trade", "bg_whaling",
    "bg_financial_districts", "bg_manor_houses", "bg_company_headquarter",
    "bg_company_regional_headquarter", "bg_private_infrastructure",
})
GOVERNMENT_GROUPS = frozenset({
    "bg_bureaucracy", "bg_technology", "bg_construction", "bg_naval_administration",
    "bg_army_logistics_center", "bg_naval_logistics_center", "bg_naval_fortification",
})
MILITARY_UNIT_GROUPS = frozenset({"bg_army", "bg_conscription"})


def _number(value: Any, *, positive: bool = False) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0 or (positive and number == 0):
        return None
    return number


def _construction(gd: GameData, key: str, costs: dict[str, float]) -> tuple[float | None, str]:
    if key in costs:
        points = _number(costs[key], positive=True)
        return points, "observed construction" if points is not None else "invalid observed construction"
    points = _number(gd.buildings[key].get("construction"), positive=True)
    return points, "static construction" if points is not None else "unknown construction"


def _wage(snap: Snapshot, state_id: int) -> tuple[float | None, str]:
    def rates(state):
        return [rate for key, row in state.buildings.items()
                if row.levels > 0 and "subsistence" not in key
                and (rate := _number(row.wage_rate, positive=True)) is not None]
    state = snap.state(state_id)
    local = rates(state) if state is not None else []
    if local:
        return median(local), "observed local wages"
    national = [rate for state in snap.states for rate in rates(state)]
    return (median(national), "observed national wages") if national else (None, "unobserved wages")


def estimate(gd: GameData, snap: Snapshot, decision: Decision, researched: set[str],
             costs: dict[str, float]) -> ProjectCost:
    """Reserve gross running expense; never credit commercial profits to treasury.

    For government buildings, each unlocked PM group contributes the maximum
    nonnegative input bill plus maximum nonnegative employment across its options.
    This is a conservative choice of static PMs, not a bound on future prices or
    throughput. A new construction sector's future material bill is additional to
    the construction cost of erecting it; existing sector bills are already in the
    country balance. Reserve the new level's gross inputs as well as wages.
    Ports use a gross cost reservation because their ownership is not observed.
    """
    key = decision.args.get("building")
    if decision.kind != "build" or key not in gd.buildings:
        return ProjectCost(None, None, "unknown building or unsupported action")
    points, construction_source = _construction(gd, key, costs)
    if "operating_weekly" in decision.args:
        amount = _number(decision.args["operating_weekly"])
        source = "explicit operating_weekly" if amount is not None else "invalid explicit operating_weekly"
        return ProjectCost(amount, points, f"{source}; {construction_source}")

    building = gd.buildings[key]
    group = building.get("group")
    state_id = decision.args.get("state")
    state = snap.state(state_id)
    row = state.buildings.get(key) if state is not None else None
    if group in MILITARY_UNIT_GROUPS:
        return ProjectCost(None, points, f"military-unit upkeep absent from building PMs; {construction_source}")
    if row is not None and row.subsidized:
        return ProjectCost(None, points, f"future subsidy liability unknown; {construction_source}")
    # A port is private infrastructure in 1.13 data. Reserve its gross expense
    # conservatively until ownership/subsidy observations distinguish its financing.
    port_reservation = key == "building_port"
    if group in COMMERCIAL_GROUPS and not port_reservation:
        return ProjectCost(0.0, points, f"commercial direct maintenance only; no profit credited; {construction_source}")
    if group not in GOVERNMENT_GROUPS and not port_reservation:
        return ProjectCost(None, points, f"unknown financing group {group!r}; {construction_source}")

    rate, wage_source = _wage(snap, state_id)
    if rate is None:
        return ProjectCost(None, points, f"{wage_source}; {construction_source}")
    wage_mix = _number(cfg()["construction"].get("wage_mix"), positive=True)
    if wage_mix is None:
        return ProjectCost(None, points, f"invalid wage conversion; {construction_source}")
    wage = rate * wage_mix / 10000.0
    laws = {law.key for law in snap.laws.values() if law.key}
    groups = building.get("pmgs") or []
    if not groups:
        return ProjectCost(None, points, f"missing production groups; {construction_source}")
    sector = group == "bg_construction"
    inputs_cost, workers = 0.0, 0.0
    base_fallback: set[str] = set()
    for pmg in groups:
        options = [gd.pms[pm] for pm in (gd.pmgs.get(pmg) or {}).get("pms", [])
                   if economy.pm_unlocked(gd, pm, researched, laws)]
        if not options:
            return ProjectCost(None, points, f"missing unlocked production methods: {pmg}; {construction_source}")
        group_inputs, group_workers = [], []
        for pm in options:
            employees = list((pm.get("employment") or {}).values())
            if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in employees):
                return ProjectCost(None, points, f"unknown employment coefficients; {construction_source}")
            group_workers.append(max(0.0, sum(employees)))
            bill = 0.0
            for good, quantity in (pm.get("inputs") or {}).items():
                if not isinstance(quantity, (int, float)) or not math.isfinite(quantity):
                    return ProjectCost(None, points, f"unknown input coefficient: {good}; {construction_source}")
                if quantity <= 0:
                    continue
                price = _number((snap.prices.get(good) or {}).get("price"), positive=True)
                if price is None:
                    price = _number((gd.goods.get(good) or {}).get("cost"), positive=True)
                    base_fallback.add(good)
                if price is None:
                    return ProjectCost(None, points, f"unknown input price: {good}; {construction_source}")
                bill += quantity * price
            group_inputs.append(bill)
        inputs_cost += max(group_inputs)
        workers += max(group_workers)
    if inputs_cost <= 0 and workers <= 0:
        return ProjectCost(None, points, f"government expense not represented in PM data; {construction_source}")
    amount = inputs_cost + workers * wage
    if not math.isfinite(amount):
        return ProjectCost(None, points, f"nonfinite cost estimate; {construction_source}")
    detail = "future sector materials and standing wages; existing bills remain in balance" if sector else "gross input and wage estimate"
    source = f"{detail}; unlocked-PM envelope; {wage_source}; throughput/ownership not observed"
    if port_reservation:
        source += "; private port gross reservation"
    if base_fallback:
        source += "; static base-price fallback: " + ",".join(sorted(base_fallback))
    return ProjectCost(amount, points, f"{source}; {construction_source}")
