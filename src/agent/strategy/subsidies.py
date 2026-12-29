"""补贴关键工业：先止损保就业，等盈利后取消补贴，让私有化能接手（养大实业家）。

大清 1.13 攻略链：学校法只有实业家支持 → 实业家需要持有盈利的工厂 → 亏损厂没人买；
先补贴纺织 / 家具 / 玻璃 / 工具 / 造纸 / 食品等工业，利润率回到阈值以上后取消补贴，
`privatization.py` 就能把它们卖给私人。

但 1856 实测补贴累计到 29 个建筑、约 49k/周（收入的 10.9%），私有化仍为 0，
所以加两道闸：总额不超过收入的 max_total_share（默认 3%），超出时优先取消补贴金额最大的
非战略建筑（工具/造纸/军工保护）；新建补贴也必须给总额留出余量。
"""

from __future__ import annotations

from math import isfinite

from agent.observe import Snapshot
from agent.strategy.config import Decision, cfg, profile
from agent.strategy import budget, economy, industry, materials

DEFAULT_KEYS = (
    "building_textile_mill", "building_furniture_manufactory", "building_glassworks",
    "building_tooling_workshop", "building_paper_mill", "building_food_industry",
    "building_arms_industry", "building_chemical_industry", "building_steel_mill",
)


def _amount(value: object, *, signed: bool = False) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return amount if isfinite(amount) and (signed or amount >= 0) else None


def _total(snap: Snapshot) -> float | None:
    if snap.country.get("subsidies") is not None:
        return _amount(snap.country["subsidies"])
    values = [_amount(row.subsidy_cost) for state in snap.states
              for row in state.buildings.values() if row.subsidized]
    return None if any(v is None for v in values) else sum(values)


def weekly_reservation(snap: Snapshot, decision: Decision) -> float | None:
    """当前全栋现金流的压力预留，非游戏报价或未来补贴上限。

    earnings 已扣投入品；不把正收入用来抵减工资/税费责任。字段是整栋
    每周金额，不能再乘 levels。扩招、价格变化和游戏补贴算法仍可能超出
    这项估算，必须在结算后持续核对实际支出。
    """
    if not decision.args.get("on"):
        return 0.0
    state = snap.state(decision.args.get("state"))
    row = state.buildings.get(decision.args.get("building")) if state else None
    if row is None or row.levels <= 0 or not getattr(row, "financials_complete", True):
        return None
    earnings = _amount(row.earnings, signed=True)
    expenses = [_amount(x) for x in (row.wages_expense, row.tariffs_paid, row.tolls_paid)]
    quoted = _amount(decision.args.get("weekly_reservation", 0))
    if earnings is None or quoted is None or any(x is None for x in expenses):
        return None
    stress = (sum(expenses) + max(0.0, -earnings)) * 1.25
    if decision.args.get("startup") and quoted > 0 and isfinite(stress):
        return max(stress, quoted)  # zero jobs today, reserve for full staffing
    return max(stress, quoted) if stress > 0 and isfinite(stress) else None


def admission_reason(snap: Snapshot, decision: Decision, pending_subsidies: float = 0.0) -> str:
    """发送前复核；pending_subsidies 是本批未结算补贴预留，不能预支撤补节省。

    补贴份额与现金流分别核算。
    """
    if not decision.args.get("on"):
        return ""
    quote = weekly_reservation(snap, decision)
    total, income = _total(snap), _amount(snap.country.get("income"))
    share = _amount((profile(snap).get("subsidies") or {}).get("max_total_share", .03))
    pending = _amount(pending_subsidies)
    if quote is None or total is None or income is None or share is None or pending is None:
        return "补贴压力预留或总额/收入未知"
    if income <= 0 or share <= 0 or total + pending + quote > income * share:
        return "补贴压力预留超过收入份额余量"
    if not budget.can_spend(snap, weekly=quote + pending):
        return "补贴压力预留超过持续盈余或现金储备"
    return ""


def candidates(snap: Snapshot) -> list[Decision]:
    if budget.emergency(snap):
        # 紧急削支覆盖全部州/全部建筑，不受战略保护、名单或每月取消数量上限限制。
        return [Decision("subsidy", {"state": s.id, "building": key, "on": False},
                         f"财政紧急：取消补贴（{s.name} {key}，省 {row.subsidy_cost:,.0f}/周）")
                for s in snap.states for key, row in s.buildings.items() if row.subsidized]
    spec = profile(snap).get("subsidies") or {}
    if not spec:
        return []
    keys = set(spec.get("buildings") or DEFAULT_KEYS)
    # 实际现金流：GetProfitability 是“相对世界平均的生产率”，不是盈亏
    max_profit = float(spec.get("max_profit", 0.0))
    max_remove = int(spec.get("max_remove_per_month", 3))
    min_level = int(spec.get("min_level", 3))
    protect = set(spec.get("protect_buildings") or ())
    income = _amount(snap.country.get("income"))
    share = _amount(spec.get("max_total_share", 0.03))
    room = income * share if income is not None and share is not None else None
    total = _total(snap)
    add: list[tuple] = []
    remove: list[tuple[str, tuple]] = []
    for s in snap.states:
        if not s.incorporated:
            continue
        for key, row in s.buildings.items():
            if key not in keys or row.levels <= 0:
                continue
            try:
                profit = _amount(row.profit, signed=True)
            except (TypeError, ValueError):
                profit = None
            if not getattr(row, "financials_complete", True):
                profit = None
            if row.subsidized:
                why = ""
                if profit is not None and profit > 0:
                    why = f"实际周利润 +{profit:,.0f}"
                elif row.levels < min_level:
                    why = f"只有 {row.levels} 级"
                elif room is not None and total is not None and total > room and key not in protect:
                    why = f"补贴总额 {total:,.0f}/周超过收入的 {spec.get('max_total_share', 0.03):.0%}"
                if why:
                    remove.append((why, (s, key, row)))
            elif profit is not None and profit < max_profit and row.levels >= min_level:
                add.append((s, key, row))
    # 先砍省钱最多的（GetSubsidies 的周支出），再砍小额
    remove.sort(key=lambda t: -(t[1][2].subsidy_cost or 0.0))
    add.sort(key=lambda t: (t[2].profit, -t[2].levels))
    out: list[Decision] = []
    for why, (s, key, row) in remove[:max_remove]:
        out.append(Decision("subsidy", {"state": s.id, "building": key, "on": False},
                            f"取消补贴（{s.name} {key}：{why}，省 {row.subsidy_cost:,.0f}/周）", score=1e3))
    # 撤补尚未执行/结算，不能将拟节省金额当成可用空间。
    for s, key, row in add:
        decision = Decision("subsidy", {"state": s.id, "building": key, "on": True},
                            f"补贴亏损工业（{s.name} {key}，实际周利润 {row.profit:,.0f}，"
                            f"{row.levels} 级）", score=1e4)
        quote = weekly_reservation(snap, decision)
        if quote is None:
            continue
        decision.args.update(weekly_reservation=quote,
                             reservation_source="current_cashflow_stress_1.25;not_game_quote")
        decision.why += f"；压力预留 {quote:,.0f}/周（估算，非未来支出上限）"
        out.append(decision)
    return out


def startup(gd, world, facts, memory):
    """Temporarily seed one dormant upstream plant, subject to normal subsidy limits."""
    spec = profile(world).get("subsidies", {})
    active = False
    for item in memory.startup_subsidies.values():
        state = world.state(item["state"])
        row = state.buildings.get(item["building"]) if state else None
        if not row or not row.subsidized:
            continue
        active = True
        market = world.prices.get(item["good"], {})
        profitable = (row.financials_complete and row.profit > 0 and (market.get("buy") or 0) > 1)
        if profitable and item["good"] in ("steel", "sulfur") and item["good"] in spec.get("startup", {}):
            # Temporary exports can create orders before even one domestic
            # consumer has adopted the new method. Only exit *early* once we
            # can see a staffed buyer, or when the time/budget limits bite.
            buyer = spec["startup"][item["good"]][1]
            profitable = any(
                not s.isolated and (b := s.buildings.get(buyer)) and b.levels
                and _amount(b.employment) is not None and b.employment >= .5
                and any(gd.pms.get(pm, {}).get("inputs", {}).get(item["good"], 0) > 0 for pm in b.current_pms)
                for s in world.states)
        expired = facts.month - item["month"] >= spec.get("startup_months", 6)
        excessive = (_total(world) or 0) > (world.country.get("income") or 0) * spec.get("max_total_share", .015)
        if profitable or expired or excessive:
            yield Decision("subsidy", dict(state=state.id, building=item["building"], on=False),
                           f"{item['good']} 已有实际需求并盈利" if profitable else "试产到期或超额，停止补贴")
    if active or not spec.get("startup") or world.wars or world.threatened or facts.treasury.emergency:
        return
    laws = {law.key for law in world.laws.values()}
    producers = cfg()["construction"]["supply_chains"]["producers"]
    for good, (tech, buyer) in spec["startup"].items():
        if tech not in world.researched or not any(
                b and b.levels and not s.isolated for s in world.states if (b := s.buildings.get(buyer))):
            continue
        market = world.prices.get(good, {})
        orders = [_amount(market.get(k)) for k in ("buy", "sell")]
        if any(v is None or v >= 2 for v in orders):
            continue
        batch = industry.startup_batch(gd, world, good, buyer, world.researched, laws, memory.blocked)
        if batch == 0:
            continue
        key = producers[good]
        locations = [(s, row) for s in world.states if (row := s.buildings.get(key)) and row.levels]
        if not locations or any(row.subsidized or row.queued for _, row in locations):
            continue
        methods = gd.pmgs[gd.buildings[key]["pmgs"][0]]["pms"]
        unlocked = [gd.pms[pm] for pm in methods if economy.pm_unlocked(gd, pm, world.researched, laws)]
        if not unlocked:
            continue
        for s, row in sorted(locations, key=lambda pair: pair[1].levels):
            if (not s.incorporated or s.isolated or row.levels > 2 or not row.can_subsidize
                    or not row.financials_complete or row.employment is None or row.employment > .15
                    or memory.blocked.get(f"subsidy:{s.id}:{key}:True", 0) > facts.month):
                continue
            if batch is not None:
                possible = industry.full_supply(gd, world, good, row, world.researched, laws)
                limit = profile(world)["industrialization"]["input_buy_sell_limit"]
                if not possible or orders[0] + batch > limit * possible:
                    continue
            # At this staffing level today's wage bill understates the risk.
            # Price full output inputs, plus a per-level payroll contingency.
            current = materials.current_method(gd, row, methods[0])
            method = gd.pms[current] if current else unlocked[0]
            inputs = {g: q * row.levels for g, q in method["inputs"].items() if q > 0}
            if materials.risk(world, inputs, {}):
                continue
            full = max(sum(q * (world.prices.get(g, {}).get("price") or gd.goods[g]["cost"])
                           for g, q in pm["inputs"].items()) for pm in unlocked)
            quote = row.levels * (full + 1000)
            args = dict(state=s.id, building=key, on=True, startup=good, weekly_reservation=quote)
            yield Decision("subsidy", args, f"{s.name} 试产 {good}，下游 {buyer} 已可用，最多 {spec['startup_months']} 月")
            break
