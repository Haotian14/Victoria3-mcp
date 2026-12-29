"""生产方式：已建成的建筑按「增加值 − 工资」挑每组最赚钱的已解锁方式。

- 只在差距明显时换：目标方式利润领先 SWITCH_MARGIN 以内的都算「可接受」，现行方式在其中就不动；
  换过的建筑执行后冷却 24 个月。普鲁士自测里 10% 的门槛不够：纺织厂在两种方式间来回切了 34 次 ——
  自己一产出，那种商品就跌价，「最优」又翻回去，每次切换还有一段适应期的减产；
- 产出不是商品的方式组不碰（建造部门、行政机构）：模型只看得到投入成本、看不到建造点数，
  会把铁框架降回木制（普鲁士自测建造力因此从 45 掉到 24）；
- 投入在本国市场上没人卖（卖单为 0）的方式不选，否则一换就短缺；
- 每月最多处理 MAX_PER_MONTH 个建筑（按等级从大到小轮流），读列表很费往返。
"""

from __future__ import annotations

from agent.gamedata import GameData
from agent.observe import Snapshot
from agent.strategy import administration, economy, growth, industry, materials
from agent.strategy.facts import ESSENTIALS, amount
from agent.strategy.config import Decision, cfg, profile
from agent.strategy.construction import ADMIN, FINANCIAL, SECTOR, UNIVERSITY, _prices, _wage_rates
from agent.strategy.living_standards import protects_staples

FINANCIAL_PRIVATE = "pm_financial_district_privately_owned"
# 1.13 调研里 PM 错配最严重、收益最大的行业：每月优先扫，不让庄园/生存农场挤掉
PM_PRIORITY = ("building_paper_mill", "building_furniture_manufactory", "building_livestock_ranch",
               "building_tooling_workshop", "building_logging_camp", "building_fishing_wharf")

SWITCH_MARGIN = 0.25
MAX_PER_MONTH = 12
LOGGING = "building_logging_camp"


def employment_delta(gd: GameData, pm: str) -> int:
    """PM 的净雇佣变化：正数=增岗，负数=省人。游戏数据里减岗 PM 直接写负值。"""
    return sum(int(v) for v in (gd.pms.get(pm, {}).get("employment") or {}).values())


def labor_surplus(snap: Snapshot) -> bool:
    """自给农 + 失业是否超过人口阈值：大清早期几乎总是 True。"""
    spec = cfg().get("production") or {}
    ratio = float(spec.get("labor_surplus_ratio", 0.05))
    pop = snap.country.get("population") or 0.0
    return bool(pop and sum(s.labor for s in snap.states) > pop * ratio)


def _necessity_shortage(gd: GameData, pm: str, prices: dict[str, float],
                        base: dict[str, float]) -> bool:
    """该 PM 产出的必需品是否 >125% 基准价：短缺时可以破例机械化降成本。"""
    ratio = float((cfg().get("production") or {}).get("necessity_price_ratio", 1.25))
    return any(base.get(g) and prices.get(g, 0.0) > base[g] * ratio
               for g in gd.pms.get(pm, {}).get("outputs", ()))


def _price_ratio(prices: dict[str, float], base: dict[str, float], good: str) -> float:
    return prices.get(good, 0.0) / base[good] if base.get(good) else 999.0


def scan_rows(gd, snap, offset):
    """采集与候选共用同一批轮转建筑。"""
    skip = set(cfg()["skip_buildings"])
    skip.add(FINANCIAL)

    owned = [(s, key, row) for s in snap.states for key, row in s.buildings.items()
             if row.levels > 0 and key in gd.buildings and key not in skip and "subsistence" not in key]
    owned.sort(key=lambda t: -t[2].levels)
    if not owned:
        return []
    # 优先检查 PM 收益最大的行业；庄园/生存农场等级再高也不该占满每月名额
    priority = [t for t in owned if t[1] in PM_PRIORITY]
    priority.sort(key=lambda t: -t[2].levels)
    rest = [t for t in owned if t[1] not in PM_PRIORITY]
    priority_quota = max(MAX_PER_MONTH - len(rest), MAX_PER_MONTH // 2)
    ordinary_quota = MAX_PER_MONTH - min(len(priority), priority_quota)
    start = offset * ordinary_quota % len(rest) if rest else 0
    rest = rest[start:] + rest[:start]
    # Rotate both groups and reserve scanning room for ordinary industries.
    # A fixed priority prefix can otherwise hide every other building forever.
    start = offset * priority_quota % len(priority) if priority else 0
    priority = priority[start:] + priority[:start]
    owned = priority[:priority_quota] + rest[:ordinary_quota]
    if len(owned) < MAX_PER_MONTH:
        owned += priority[priority_quota:priority_quota + MAX_PER_MONTH - len(owned)]
    # A trial subsidy is short-lived. Do not miss it because a small consumer
    # is at the tail of a national PM scan. Prefer batches small enough to use
    # the first actual output without exceeding the shared supply ledger.
    spec = profile(snap).get("subsidies", {})
    selected = {(s.id, k) for s, k, _ in owned}
    for good, (_, consumer) in spec.get("startup", {}).items():
        producer = cfg()["construction"]["supply_chains"]["producers"][good]
        trial_sites = [(s, row) for s in snap.states if (row := s.buildings.get(producer)) and row.subsidized]
        if not trial_sites:
            continue
        for state, row in trial_sites:
            if (state.id, producer) not in selected:
                owned.append((state, producer, row))
                selected.add((state.id, producer))
        choices = [(s, consumer, b) for s in snap.states if not s.isolated and
                   (b := s.buildings.get(consumer)) and b.levels and consumer not in skip]
        for s, k, b in sorted(choices, key=lambda v: (v[2].levels, v[0].id))[:3]:
            if (s.id, k) not in selected:
                owned.append((s, k, b))
                selected.add((s.id, k))
    # Also inspect a bounded rotation of small mining consumers. A single
    # large mine may exceed the entire market's spare input supply.
    policy = profile(snap).get("industrialization", {})
    quota = policy.get("frame_transition", {}).get("mine_samples", 0)
    market = snap.prices.get("explosives", {})
    if quota and (market.get("sell") or 0) > (market.get("buy") or 0) > 0:
        unit = gd.pms["pm_nitroglycerin_building_iron_mine"]["inputs"]["explosives"]
        limit = market["sell"] * policy["frame_supply_share"] / unit
        sites = [(s, key, b) for s in snap.states if not s.isolated
                 for key, b in s.buildings.items() if key.endswith("_mine") and key in gd.buildings and b.levels
                 and (s.id, key) not in selected and (b.employment or 0) >= policy["frame_transition"]["min_staffing"]
                 and b.levels + b.queued <= limit]
        sites.sort(key=lambda r: (r[2].levels + r[2].queued, r[0].id, r[1]))
        start = (offset * quota) % len(sites) if sites else 0
        owned.extend((sites[start:] + sites[:start])[:quota])
    return owned


def _mine_upgrade(gd, world, facts, sample, researched, laws, policy):
    """Choose one profitable buyer for idle input capacity ahead of a steel switch."""
    funding = facts.funding
    if (not funding or funding.gap <= 0 or "steel_frame_buildings" not in researched
            or not facts.previous_prices or getattr(world, "wars", ()) or getattr(world, "threatened", False)):
        return None
    market = world.prices.get("explosives", {})
    if not (market.get("sell") or 0) > (market.get("buy") or 0) > 0:
        return None
    if not any((b := s.buildings.get("building_explosives_factory")) and b.levels
               and amount(b.employment) and b.employment < policy["min_staffing"]
               for s in world.states if not s.isolated):
        return None
    gaps = materials.frame_bottlenecks(gd, world, researched, laws, funding.hiring,
                                       multiplier=funding.capacity_multiplier)
    if not gaps.get("explosives"):
        return None
    reserved = materials.outstanding(gd, world, funding.hiring, multiplier=funding.capacity_multiplier)
    choices = []
    for state, key, row in sample:
        if (not key.endswith("_mine") or not amount(row.wage_rate) or row.wage_rate <= 0
                or row.subsidized or state.famine or state.id < 0):
            continue
        wage = row.wage_rate * cfg()["construction"]["wage_mix"] / 10000
        for group in gd.buildings[key]["pmgs"]:
            methods = gd.pmgs[group]["pms"]
            if "pm_no_explosives" not in methods:
                continue
            for target in methods:
                method = gd.pms[target]
                if not method["inputs"].get("explosives") or not economy.pm_unlocked(gd, target, researched, laws):
                    continue
                extra = materials.extra_inputs(gd, row, target)
                if not extra or materials.risk(world, extra, reserved, conversion=True):
                    continue
                good, quantity = next(iter(method["outputs"].items()))
                p = world.prices.get(good, {})
                old = facts.previous_prices.get(good, {})
                if (not all(amount(x) and x > 0 for x in (p.get("buy"), p.get("sell"), p.get("price"),
                                                           p.get("base"), old.get("price")))
                        or min(p["price"], old["price"]) < policy["min_mine_price"] * p["base"]
                        or p["sell"] + quantity * (row.levels + row.queued) > p["buy"] * policy["max_mine_supply_ratio"]):
                    continue
                margin = industry.method_margin(gd, world, state, row, target, wage, facts.previous_prices, policy)
                if margin:
                    choices.append(Decision("set_pm", dict(state=state.id, building=key, pm=target, acceptable=[target]),
                                            f"{state.name} {good} 增产，现有炸药可承担整州新增 {extra['explosives']:g}，"
                                            f"按调整后价格估计每级周收益增加 {margin:,.0f}", margin * row.levels))
    return max(choices, key=lambda item: item.score, default=None)


def candidates(gd: GameData, snap: Snapshot, researched: set[str], offset: int = 0, facts=None) -> list[Decision]:
    prices = _prices(gd, snap)
    base = gd.base_prices()
    jobs = labor_surplus(snap)
    laws = {l.key for l in snap.laws.values() if l.key}
    wages, wage_all = _wage_rates(snap)
    mix = cfg()["construction"]["wage_mix"]
    no_supply = {g for g, p in snap.prices.items() if not p.get("sell")}

    out: list[Decision] = []
    sample = scan_rows(gd, snap, offset)
    policy = profile(snap).get("industrialization", {}).get("frame_transition") if facts else None
    mine = _mine_upgrade(gd, snap, facts, sample, researched, laws, policy) if policy else None
    if mine:
        out.append(mine)
    for s, key, row in sample:
        if mine and mine.args["state"] == s.id and mine.args["building"] == key:
            continue
        wage = wages.get(s.id, wage_all) * mix / 10000.0
        for pmg in gd.buildings[key]["pmgs"]:
            if key == LOGGING and pmg == "pmg_hardwood" and profile(snap).get("logging"):
                continue  # Only the dedicated policy reserves national hardwood supply.
            options = [pm for pm in (gd.pmgs.get(pmg) or {}).get("pms", [])
                       if economy.pm_unlocked(gd, pm, researched, laws)
                       and not (set(gd.pms[pm]["inputs"]) & no_supply)]
            if key == LOGGING and "pm_increased_hardwood" in row.current_pms:
                options = [pm for pm in options if pm != "pm_simple_forestry"]
            if len(options) < 2 or any(not gd.pms[pm]["outputs"] for pm in options):
                continue
            if jobs:
                # 就业优先：劳动力过剩时过滤净减岗 PM；必需品严重短缺时破例
                safe = [pm for pm in options
                        if employment_delta(gd, pm) >= 0 or _necessity_shortage(gd, pm, prices, base)]
                if safe:
                    options = safe

            def utility(pm):
                value = economy.pm_profit(gd, pm, prices, wage)
                if facts is None:
                    return value
                method = gd.pms[pm]
                for field, sign in (("outputs", 1), ("inputs", -1)):
                    for g, q in method[field].items():
                        weight = 2 if facts.distress and g in ESSENTIALS else 1
                        value += sign * weight * facts.shortages.get(g, 0) * q * prices.get(g, 0)
                return value
            ranked = sorted(options, key=utility, reverse=True)
            best = economy.pm_profit(gd, ranked[0], prices, wage)
            ok = [pm for pm in ranked if utility(pm) >= utility(ranked[0]) - abs(utility(ranked[0])) * SWITCH_MARGIN]
            if not set(ok).isdisjoint(row.current_pms):
                continue
            if not industry.consumer_viable(gd, snap, row, ranked[0]):
                continue
            if policy:
                if protects_staples(gd, snap, facts, row, ranked[0]):
                    continue
                if not industry.method_margin(gd, snap, s, row, ranked[0], wage, facts.previous_prices, policy):
                    continue
            out.append(Decision("set_pm", {"state": s.id, "building": key, "pm": ranked[0], "acceptable": ok},
                                f"{s.name} {pmg}：每级周利润 {best:,.0f}"))
    return out


def logging_candidates(gd: GameData, snap: Snapshot, researched: set[str], *, blocked=None) -> list[Decision]:
    """按整州净产量和调整后的价格平衡软硬木，不预支在建或空缺岗位的产量。"""
    spec = profile(snap).get("logging") or {}
    soft, hard = spec.get("softwood_pm"), spec.get("hardwood_pm")
    if not soft or not hard:
        return []
    methods = gd.pmgs.get("pmg_hardwood", {}).get("pms", ())
    if soft not in methods or hard not in methods or methods.index(soft) >= methods.index(hard):
        return []
    buffer = max(0., spec.get("hardwood_buffer", .10))
    margin = max(0., spec.get("switch_margin", .12))
    limit = max(0, int(spec.get("max_per_month", 3)))
    buy, sell, price, base = {}, {}, {}, {}
    for good in ("wood", "hardwood"):
        market = snap.prices.get(good) or {}
        buy[good], sell[good] = market.get("buy"), market.get("sell")
        price[good], base[good] = market.get("price"), market.get("base", gd.goods[good]["cost"])
        if (not all(amount(n) and n >= 0 for n in (buy[good], sell[good]))
                or not all(amount(n) and n > 0 for n in (price[good], base[good]))):
            return []
    hard_target = buy["hardwood"] + buy["hardwood"] * buffer
    # Leave a dead band between shortage and surplus; never reverse direction
    # within a batch or use one proposed switch to finance a second one.
    if sell["hardwood"] > hard_target and buy["wood"] > sell["wood"]:
        increase, reduce = "wood", "hardwood"
    elif sell["hardwood"] < buy["hardwood"] and sell["wood"] > buy["wood"]:
        increase, reduce = "hardwood", "wood"
    else:
        return []
    floor = hard_target if reduce == "hardwood" else buy["wood"]
    ceiling = buy[increase] + buy[increase] * buffer

    def projected(good, supply):
        # 1.15.3 market price range. Never quote a gain above today's price
        # or a loss below it, even when the visible price has not settled.
        demand = buy[good]
        # Every candidate leaves strictly positive output on both sides.
        imbalance = (demand - supply) / min(demand, supply) if demand else -1
        expected = base[good] * (1 + .75 * max(-1., min(1., imbalance)))
        return (min if good == increase else max)(price[good], expected)

    laws = {law.key for law in snap.laws.values() if law.key}
    configured = methods[methods.index(soft):methods.index(hard) + 1]
    allowed = [pm for pm in configured if economy.pm_unlocked(gd, pm, researched, laws)]
    month = snap.date.year * 12 + snap.date.month
    choices = []
    for state in snap.states:
        row = state.buildings.get(LOGGING)
        if (not row or state.isolated or state.id < 0 or not amount(row.levels) or row.levels <= 0
                or not amount(row.employment) or not 0 < row.employment <= 1
                or (blocked or {}).get(f"pm:{state.id}:{LOGGING}", 0) > month):
            continue
        current = [pm for pm in row.current_pms if pm in methods]
        if len(current) != 1:
            continue
        old = gd.pms[current[0]]["outputs"]
        staffed = row.levels * row.employment
        for target in allowed:
            # Increased hardwood requires the sawmill group to be running.
            if target == "pm_increased_hardwood" and not set(row.current_pms).intersection(
                    {"pm_saw_mills", "pm_electric_saw_mills"}):
                continue
            new = gd.pms[target]["outputs"]
            gain = staffed * (new.get(increase, 0) - old.get(increase, 0))
            loss = staffed * (old.get(reduce, 0) - new.get(reduce, 0))
            if gain > 0 and loss > 0:
                choices.append((state, row, target, gain, loss))

    decisions, changed = [], set()
    initial = sell.copy()
    batch_value = 0.
    while len(decisions) < limit:
        best = None
        for state, row, target, gain, loss in choices:
            if state.id in changed:
                continue
            after_gain, after_loss = sell[increase] + gain, sell[reduce] - loss
            if after_loss <= 0 or after_loss < floor or after_gain > ceiling:
                continue
            gain_price, loss_price = projected(increase, after_gain), projected(reduce, after_loss)
            # Reprice the entire proposed batch. A marginal addition can
            # destroy the earlier states' benefit as the two prices converge.
            lost_value = (initial[reduce] - after_loss) * loss_price
            value = (after_gain - initial[increase]) * gain_price - lost_value
            if value <= margin * lost_value or value - batch_value <= margin * loss * loss_price:
                continue
            rank = (value - batch_value, -state.id)
            if best is None or rank > best[0]:
                best = rank, state, row, target, gain, loss
        if not best:
            break
        rank, state, row, target, gain, loss = best
        batch_value += rank[0]
        sell[increase] += gain
        sell[reduce] -= loss
        changed.add(state.id)
        decisions.append(Decision("set_pm", dict(state=state.id, building=LOGGING, pm=target, acceptable=[target]),
                                  f"{state.name} 伐木 {row.levels} 级，雇佣 {row.employment:.0%}，"
                                  f"预计每周 {increase} +{gain:g}、{reduce} −{loss:g}，"
                                  f"按调整后价格估算产值净增 {rank[0]:,.0f}/周，"
                                  f"本批硬木供需 {sell['hardwood']:.0f}/{buy['hardwood']:.0f}"))
        if sell[increase] >= buy[increase]:
            break
    return decisions


def construction_pm_candidates(gd: GameData, snap: Snapshot, researched: set[str], *,
                               facts=None, blocked=None) -> list[Decision]:
    """按实价优先选钢框架，其次铁框架。只升级，协调器逐州核算新增材料费。"""
    spec = cfg()["construction"]["construction_pm"]
    base = gd.base_prices()
    laws = {l.key for l in snap.laws.values() if l.key}
    frames = gd.pmgs[gd.buildings[SECTOR]["pmgs"][0]]["pms"]
    industrial = profile(snap).get("industrialization")
    transition = (industrial or {}).get("frame_transition")
    funding = facts.funding if facts else None
    scale = funding.capacity_multiplier if funding else 1.
    hiring = funding.hiring if funding else {}
    reserved = materials.outstanding(gd, snap, hiring, multiplier=scale)
    available = funding.gap if funding else None
    month = snap.date.year * 12 + snap.date.month
    if transition:
        if any(s.famine for s in snap.states) or (facts and facts.treasury.emergency):
            return []
        if funding:
            available -= sum((row.queued + hiring.get(str(s.id), 0)) * growth.capacity_gain(gd, row) * scale
                             for s in snap.states if (row := s.buildings.get(SECTOR)))
    out, changed = [], set()
    for good in ("steel", "iron"):
        market = snap.prices.get(good, {})
        price = market.get("price") or 0
        target = spec[good]
        if not (0 < price <= (market.get("base") or base[good]) * spec[good + "_price_ratio"]
                and economy.pm_unlocked(gd, target, researched, laws)
                and all(snap.prices.get(g, {}).get("sell") != 0 for g in gd.pms[target]["inputs"])):
            continue
        acceptable = frames[frames.index(target):]
        rows = [(s, row) for s in snap.states if (row := s.buildings.get(SECTOR)) and row.levels > 0
                and not s.isolated and s.id not in changed and set(acceptable).isdisjoint(row.current_pms)]
        rows.sort(key=lambda t: (t[1].levels + t[1].queued, t[0].id))
        name = gd.pms[target]["name"].get("zh", target)
        for s, row in rows:
            if len(out) >= spec["max_per_month"]:
                return out
            old = materials.current_method(gd, row, target)
            if not old or (blocked or {}).get(f"pm:{s.id}:{SECTOR}", 0) > month:
                continue
            extra = materials.extra_inputs(gd, row, target, multiplier=scale)
            if materials.risk(snap, extra, reserved, conversion=True):
                continue
            if not industrial and out and reserved[good] + extra.get(good, 0) > (market.get("sell") or 0) / 4:
                continue
            score, cost = 0., ""
            if transition:
                gain = growth.capacity_gain(gd, row, target) * scale
                if not materials.frame_staffed(gd, s, row, old, target, transition):
                    continue
                if available is not None and gain > available + .001:
                    continue
                prices = materials.frame_prices(gd, snap, row, target, extra, reserved,
                                                facts.previous_prices if facts else None)
                if not prices:
                    continue
                old_unit, new_unit = prices
                saving = 1 - new_unit / old_unit
                staple_stress = facts and (facts.grain_at_risk or facts.shortages.get("grain", 0) > .18)
                if saving < transition["min_unit_saving"] * (3 if staple_stress else 1):
                    continue
                score = 280 if staple_stress else 280 + min(50, 150 * saving)
                cost = f"，单位用料估值 {old_unit:.0f}→{new_unit:.0f}，新增 {gain:g} 点"
                if available is not None:
                    available -= gain
            reserved.update(extra)
            changed.add(s.id)
            need = "、".join(f"{g} +{q:g}" for g, q in extra.items())
            out.append(Decision("set_pm", {"state": s.id, "building": SECTOR, "pm": target, "acceptable": acceptable},
                                f"{s.name} 建造部门 → {name}（整州新增 {need}{cost}）", score))
    return out


def financial_candidates(gd: GameData, snap: Snapshot, researched: set[str]) -> list[Decision]:
    """金融区保持私人所有：每级 +50 资本家，是养大实业家最直接的单一杠杆。
    公开交易 PM（mutual_funds）会把 25 店主换成 25 官僚，对实业家更差，所以不选。"""
    if FINANCIAL not in gd.buildings or not economy.pm_unlocked(gd, FINANCIAL_PRIVATE, researched, None):
        return []
    out: list[Decision] = []
    for s in snap.states:
        row = s.buildings.get(FINANCIAL)
        if row is None or row.levels <= 0 or FINANCIAL_PRIVATE in row.current_pms:
            continue
        out.append(Decision("set_pm", {"state": s.id, "building": FINANCIAL, "pm": FINANCIAL_PRIVATE,
                                       "acceptable": [FINANCIAL_PRIVATE]},
                            f"{s.name} 金融区 → 私人所有（每级 +50 资本家）"))
    return out


def university_candidates(gd: GameData, snap: Snapshot, researched: set[str]) -> list[Decision]:
    """大学：产出是创新、不是商品，经济账挑不了生产方式。按档案里的 pm_order 从低到高，
    取已解锁的最高一档（经院教育 → 哲学系 → 分析哲学系，创新 +50% / +100%）。"""
    order = (profile(snap).get("universities") or {}).get("pm_order") or []
    if not order:
        return []
    laws = {l.key for l in snap.laws.values() if l.key}
    out: list[Decision] = []
    for s in snap.states:
        row = s.buildings.get(UNIVERSITY)
        if row is None or row.levels <= 0:
            continue
        unlocked = [pm for pm in order if pm in gd.pms and economy.pm_unlocked(gd, pm, researched, laws)]
        if not unlocked:
            continue
        best = unlocked[-1]
        if best in row.current_pms:
            continue
        out.append(Decision("set_pm", {"state": s.id, "building": UNIVERSITY, "pm": best, "acceptable": [best]},
                            f"{s.name} 大学 → {gd.pms[best]['name'].get('zh', best)}（创新更高）"))
    return out[:8]


def administration_candidates(gd, world, facts):
    """Fund whole-state upgrades and the resulting repricing of existing paper purchases."""
    country = profile(world)
    policy = country.get("industrialization", {}).get("administration_upgrade")
    available = world.country.get("bureaucracy")
    if not policy or not amount(available) or facts.treasury.emergency:
        return []
    pipeline = administration.pipeline(gd, world)
    available += pipeline.bureaucracy
    urgent = available < 0
    flow = facts.treasury.balance - facts.pending_weekly
    if facts.funding:
        flow = min(flow, facts.funding.public_flow - facts.government_capacity * facts.unit_cost)
    budget = max(0, flow) * policy["surplus_share"]
    # Preserve the normal buffer policy. An unrelated bill can hide an
    # economic reform but does not authorize spending its entire reserve.
    buffer = country.get("institution_bureaucracy_buffer", 500)
    target = facts.bureaucracy_target if facts.enacting and not facts.reform_target else min(
        facts.bureaucracy_target, buffer)
    remaining = available - (facts.pending_bureaucracy or 0)
    reform = not urgent and facts.reform_target > max(0, remaining) and (remaining >= target or not budget)
    if urgent:
        domestic = (world.country.get("income") or 0) - (world.country.get("investment_income") or 0)
        budget += max(0, domestic) * policy["urgent_income_share"]
    elif reform:
        target = facts.reform_target
        budget = administration.reform_budget(gd, world, facts, pipeline, policy)
    deficit = -available if urgent else target - remaining
    if deficit <= 0 or budget <= 0:
        return []

    rates = cfg()["production"]["administration"]
    taxation = cfg()["production"]["tax_capacity"]
    laws = {law.key for law in world.laws.values()}
    market = administration.paper_market(world, facts)
    if not market:
        return []
    peak, base, buy, sell = market
    price = world.prices["paper"]["price"]
    paper_limit = policy["urgent_paper_ratio" if urgent else "paper_ratio"]
    existing, pending = pipeline.existing, pipeline.paper
    # Throughput can make actual purchases exceed nominal PM quantities.
    public_goods = world.country.get("government_goods")
    if amount(public_goods):
        existing = max(existing, min(buy, public_goods / price))
    rows = []
    for s in world.states:
        row = s.buildings.get(ADMIN)
        if not row or not row.levels or s.isolated or not s.incorporated:
            continue
        before = industry.public_output(row, "administration")
        if not before or not amount(row.employment) or not .8 <= row.employment <= 1:
            continue
        occupied = row.levels * row.employment
        gap = (max(0, s.tax_capacity_usage - s.tax_capacity)
               if amount(s.tax_capacity_usage) and amount(s.tax_capacity) else 0)
        for pm, after in rates.items():
            if before >= after or not economy.pm_unlocked(gd, pm, world.researched, laws):
                continue
            old = materials.current_method(gd, row, pm)
            extra = materials.extra_inputs(gd, row, pm)
            if not old or any(not amount(world.prices.get(g, {}).get("price")) or
                              world.prices[g]["price"] <= 0 for g in extra):
                continue
            cost = sum(world.prices[g]["price"] * q for g, q in extra.items())
            gain = (after - before) * occupied
            added = (taxation[pm] - taxation[old]) * occupied
            # Recover only the fraction of uncollected taxes covered by
            # new capacity. This ranks states but never finances a purchase.
            recovery = min(1, added / gap) * (s.uncollected_tax_amount or 0) if gap else 0
            if reform:
                if (not row.financials_complete or not amount(row.wages_expense) or row.wages_expense <= 0
                        or row.queued or set(extra) != {"paper"}):
                    continue
                recovery = administration.tax_recovery(s, row, taxation[old], taxation[pm], policy)
            rows.append((recovery / max(1, cost), gain, s, pm, extra, cost, recovery))
    result, used, chosen = [], {"paper": pending}, set()
    spent = repricing = 0
    for _, gain, s, pm, extra, cost, recovery in sorted(rows, key=lambda r: (-r[0], r[1], r[2].id)):
        if deficit <= 0 or len(result) >= policy["max_states"] or (reform and result):
            break
        if s.id in chosen or materials.risk(world, extra, used, conversion=False):
            continue
        impact = repricing
        if extra.get("paper"):
            batch = used["paper"] + extra["paper"]
            # 1.15.3 PRICE_RANGE = .75. Apply the price rise to this
            # batch AND the paper already used by offices and universities.
            imbalance = (buy + batch - sell) / min(buy + batch, sell)
            projected = max(peak, base * (1 + administration.PRICE_RANGE * max(-1, min(1, imbalance))))
            if projected > base * paper_limit or batch > sell * policy["max_batch_share"]:
                continue
            impact = (projected - price) * (existing + batch)
        # All four base methods employ the same 500 clerks. Existing vacancies
        # were already priced in reform_budget, independent of this switch.
        weekly = cost + max(0, impact - repricing)
        if reform:
            if s.buildings[ADMIN].employment < 1:
                # Match the executor's conservative whole-building floor
                # when a partially staffed old method cannot be netted out.
                weekly = max(weekly, gd.pms[pm]["inputs"]["paper"] * s.buildings[ADMIN].levels * price)
            if weekly > recovery:
                continue
        if spent + repricing + weekly > budget:
            continue
        chosen.add(s.id)
        spent += cost
        repricing = impact
        for good, q in extra.items():
            used[good] = used.get(good, 0) + q
        reason = (f"{s.name} 行政升级预计增加 {gain:.0f} 行政，缺口 {deficit:.0f}，"
                  f"本项每周预留 {weekly:.0f}，本批预算 {budget:.0f}")
        if reform:
            reason += f"，估计可回收税款 {recovery:.0f}，未计入可用资金"
        args = dict(state=s.id, building=ADMIN, pm=pm, acceptable=[pm], weekly_reservation=weekly)
        if reform:
            args["reservation_source"] = "reform"
        result.append(Decision("set_pm", args, reason))
        deficit -= gain
    return result
