"""Rank marginal supply, public services and expansion in comparable utility units."""
from statistics import median
from math import sqrt

from agent.observe import WorldSnapshot
from agent.strategy.facts import ESSENTIALS, MATERIALS, derive
from agent.gamedata import GameData
from agent.observe import Snapshot
from agent.strategy import economy
from agent.strategy.config import Decision, cfg, profile

SECTOR = "building_construction_sector"
ADMIN = "building_government_administration"
UNIVERSITY = "building_university"
FINANCIAL = "building_financial_district"
RAILWAY = "building_railway"
PORT = "building_port"
TRADE_CENTER = "building_trade_center"


def _wage_rates(snap: Snapshot) -> tuple[dict[int, float], float]:
    """各州（已建成的非自给 / 非政府建筑）工资率的中位数，以及全国中位数。"""
    per_state: dict[int, float] = {}
    all_rates: list[float] = []
    for s in snap.states:
        rates = [b.wage_rate for k, b in s.buildings.items()
                 if b.levels > 0 and b.wage_rate and "subsistence" not in k and k not in (ADMIN, "building_barrack")]
        if rates:
            per_state[s.id] = median(rates)
            all_rates += rates
    return per_state, median(all_rates) if all_rates else 100.0


def _prices(gd: GameData, snap: Snapshot) -> dict[str, float]:
    base = gd.base_prices()
    return {g: (snap.prices.get(g, {}).get("price") or base.get(g, 0.0)) for g in base}


def _queued(snap: Snapshot, key: str) -> int:
    return sum(s.buildings[key].queued for s in snap.states if key in s.buildings)


def steel_frame_multiplier(c: dict, researched: set[str], outputs: list[str]) -> float:
    """攻略：切钢框架前先扩玻璃/钢/工具；触发科技研究后对这些产出的建筑加权。"""
    pre = c.get("steel_frame_prebuild") or {}
    if pre and any(t in researched for t in pre.get("trigger_techs", ())) \
            and set(outputs) & set(pre.get("goods", ())):
        return float(pre.get("multiplier", 1.5))
    return 1.0


def university_target(snap: Snapshot, uni: dict) -> int:
    """按识字率动态估算大学目标等级。"""
    target = int(uni.get("target_levels") or 0)
    if not target:
        return 0
    if uni.get("dynamic"):
        literacy = snap.country.get("literacy") or 0.0
        target = max(int(uni.get("min_levels", target)),
                     int(literacy * 100 * float(uni.get("per_literacy", 1.5))))
    return target



def candidates(gd, snap, researched, costs, facts=None):
    if facts is None:
        facts = derive(gd, snap if isinstance(snap, WorldSnapshot) else WorldSnapshot.capture(snap))
    if facts.treasury.emergency or facts.government_capacity <= 0:
        return []
    spec, country = cfg()["construction"], profile(snap)
    c = snap.country
    prices = _prices(gd, snap)
    wages, national = _wage_rates(snap)
    skip = set(cfg()["skip_buildings"])
    laws = {law.key for law in snap.laws.values() if law.key}
    inputs = max((facts.shortages.get(g, 0) for g in MATERIALS), default=0)
    queued_admin = _queued(snap, ADMIN)
    queued_uni = _queued(snap, UNIVERSITY)
    bureaucracy = c.get("bureaucracy")
    deficit = 0 if bureaucracy is None else max(0, facts.bureaucracy_target - bureaucracy - 50 * queued_admin)
    gap = facts.innovation_gap
    if gap is None:
        gap = university_target(snap, country.get("universities", {})) - sum(
            s.buildings[UNIVERSITY].levels for s in snap.states if UNIVERSITY in s.buildings)
    gap -= queued_uni
    flow = max(0, facts.treasury.balance - facts.pending_weekly)
    expansion = flow / max(1, c.get("income") or 0)
    room = min(1, facts.expansion_room)
    iron_frame = spec["construction_pm"]["iron"]
    # Price the next wave of frame conversions against current iron supply.
    wooden = sum(row.levels for s in snap.states if (row := s.buildings.get(SECTOR))
                 and "pm_wooden_buildings" in row.current_pms)
    iron_demand = 0
    if wooden and economy.pm_unlocked(gd, iron_frame, researched, laws):
        extra = wooden * gd.pms[iron_frame]["inputs"]["iron"]
        iron_demand = min(1, extra / max(1, snap.prices.get("iron", {}).get("sell") or 0))
    cache, result = {}, []
    for s in snap.states:
        labor = s.labor
        infra = (s.infrastructure_usage or 0) - (s.infrastructure or 0)
        access = s.isolated or infra > 0
        tax_gap = max(0, (s.tax_capacity_usage or 0) - (s.tax_capacity or 0)) if s.tax_capacity is not None else 0
        for key, row in s.buildings.items():
            if not row.can_queue or key not in gd.buildings or s.id < 0:
                continue
            if s.isolated and key not in (RAILWAY, PORT):
                continue
            goal, utility = "", 0
            if key == SECTOR:
                if not s.incorporated or access or inputs > .65 + .2 * room or flow <= 0:
                    continue
                goal = "扩容"
                # Extra capacity has higher marginal value where existing
                # throughput is small relative to sustained free cash flow.
                leverage = flow / max(1, facts.government_capacity * facts.unit_cost)
                utility = (60 + min(65, expansion * 250) + min(150, 250 * leverage)) / (1 + inputs * (1 - .6 * room))
            elif key == ADMIN and s.incorporated:
                if deficit or tax_gap:
                    goal = "行政"
                    utility = 35 + min(80, deficit / 12) + min(55, tax_gap / 8)
            elif key == UNIVERSITY and s.incorporated and gap > 0 and labor >= 500:
                goal = "创新"
                utility = 45 + min(40, gap * 2) + room * min(95, gap * 5) / (1 + queued_uni)
            elif key in (RAILWAY, PORT) and access:
                goal, utility = "接入", 130 + min(60, max(0, infra)) + 30 * s.isolated
            elif key in (TRADE_CENTER, FINANCIAL, PORT):
                rule = country.get({TRADE_CENTER:"trade_center", FINANCIAL:"financial_districts", PORT:"ports"}[key], {})
                if row.levels + row.queued < rule.get("target_levels", 0) and s.incorporated:
                    goal, utility = "资本家" if key == FINANCIAL else "贸易与投资", 28 + 12 * inputs
            elif key not in skip:
                if not s.free_arable and s.free_arable is not None and any(x in key for x in ("farm", "plantation", "ranch")):
                    continue
                rate = row.wage_rate or wages.get(s.id, national)
                ck = key, round(rate)
                if ck not in cache:
                    cache[ck] = economy.building_economics(gd, key, prices, researched, laws,
                                                          rate * spec["wage_mix"] / 10000, costs.get(key))
                econ = cache[ck]
                if not econ.outputs or labor < econ.workers:
                    continue
                profit = max(0, econ.profit_per_construction or 0)
                utility = min(48, 9 * sqrt(profit)) * steel_frame_multiplier(spec, researched, econ.outputs)
                goal = "产业"
                needs = []
                for g, quantity in econ.outputs.items():
                    if quantity <= 0:
                        continue
                    pressure = facts.shortages.get(g, 0)
                    if g in ESSENTIALS:
                        needs.append((pressure * (165 if facts.distress else 105) + 18 * facts.distress, "民生 " + g))
                    if g in MATERIALS or g in ("paper", "coal", "steel"):
                        # Anticipate frame demand before the first observed shortage.
                        relief = pressure * 115
                        if g in ("iron", "tools", "wood"):
                            relief += room * (65 + 110 * pressure)
                        needs.append((relief, "原料 " + g))
                if needs:
                    relief, reason = max(needs)
                    if relief:
                        goal = reason
                        utility += relief
                if s.famine and set(econ.outputs) & {"grain", "fish", "meat", "groceries"}:
                    goal, utility = "饥荒", utility + 180
                utility /= 1 + max((facts.shortages.get(g, 0) for g in econ.inputs), default=0)
                # Tool shortages also depress mine profits. Keep future iron
                # demand separate so the two industries cannot starve each other.
                if econ.outputs.get("iron", 0) > 0 and 180 * iron_demand > utility:
                    goal, utility = "原料 iron", 180 * iron_demand
                if not s.incorporated:
                    utility *= .65
                if row.levels and row.employment is not None and row.employment < .6:
                    utility *= .4
            if access and goal != "接入":
                utility *= .35
            if utility > 0:
                utility /= 1 + .4 * row.queued
                result.append(Decision("build", {"state": s.id, "building": key, "goal": goal},
                                       f"{goal} · {s.name} · 效用 {utility:.1f}", utility))
    return sorted(result, key=lambda d: (-d.score, d.args["state"], d.args["building"]))
