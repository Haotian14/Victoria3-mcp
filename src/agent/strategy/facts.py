"""Pure economic, fiscal and political analysis of a single observation."""
from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Mapping

from agent.observe import WorldSnapshot, tax_waste_ratio
from agent.strategy.config import cfg, profile
from agent.strategy import institutions

ESSENTIALS = frozenset(("grain", "clothes", "furniture", "wood", "fabric", "groceries", "fish", "meat"))
MATERIALS = frozenset(("wood", "iron", "tools", "fabric"))
RUNWAY = 52  # Reassess weekly, price new liabilities against one year of drawdown.


def amount(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


@dataclass(frozen=True)
class Treasury:
    cash: float
    expenses: float
    balance: float
    reserve: float
    runway: float | None
    hazard: str

    @classmethod
    def read(cls, country):
        cash, expenses, flow = (country.get(k) for k in ("money", "expenses", "balance"))
        if not all(map(amount, (cash, expenses, flow))) or expenses < 0:
            return cls(0, 0, 0, 0, 0, "关键财政金额缺失或无效")
        credit, left = country.get("credit_max"), country.get("credit_left")
        debt = amount(credit) and amount(left) and credit - left > 1
        hazard = ""
        if cash <= 0 or debt or (country.get("interest") or 0) > 0 or any(
                country.get(k) for k in ("in_default", "bankrupt", "loan_penalty")):
            hazard = "国库耗尽、借款或违约"
        reserve = expenses * cfg()["budget"]["emergency_reserve_weeks"]
        return cls(cash, expenses, flow, reserve, cash / -flow if flow < 0 else None, hazard)

    @property
    def emergency(self):
        return bool(self.hazard or self.cash <= self.reserve or
                    (self.runway is not None and self.runway < RUNWAY))

    def covers(self, weekly, cash=0):
        if self.emergency or not all(amount(v) and v >= 0 for v in (weekly, cash)):
            return False
        # Reserve covers gross bills even if income collapses. Excess cash can
        # finance a bounded deficit without counting credit or speculative gains.
        reserve = self.reserve + weekly * cfg()["budget"]["emergency_reserve_weeks"]
        return self.cash - cash > reserve + RUNWAY * max(0, weekly - self.balance)


@dataclass(frozen=True)
class DerivedFacts:
    treasury: Treasury
    month: int
    shortages: Mapping[str, float]
    distress: bool
    sol_change: float
    radical_change: float
    innovation_gap: float | None
    tax_waste: float | None
    bureaucracy_target: float
    pending_bureaucracy: float | None
    pending_weekly: float
    government_capacity: float
    private_points: float
    unit_cost: float
    project_speed: float
    enacting: str | None
    reform_cost: float
    unity: int | None
    support: Mapping[str, float]

    @property
    def expansion_room(self):
        """Free weekly cash in multiples of one full government materials bill."""
        t = self.treasury
        if t.emergency or t.cash < 2 * t.reserve or self.government_capacity <= 0:
            return 0
        return max(0, t.balance - self.pending_weekly) / max(1, self.government_capacity * self.unit_cost)

    @property
    def queue_buffer(self):
        return min(3, int(self.expansion_room))


def shortage(row, base):
    price, buy, sell = (row.get(k) for k in ("price", "buy", "sell"))
    premium = max(0, price / base - 1) if base and price else 0
    gap = max(0, (buy - sell) / buy) if buy and sell is not None else 0
    return min(1, premium + gap * .6)


def material_rate(c):
    # Total expenses include private work. Never divide them by government points.
    rates = [c[g] / c[u] for g, u in (("construction_goods", "construction_used"),
                                      ("government_construction_goods", "government_construction_used"))
             if amount(c.get(g)) and amount(c.get(u)) and c[u] > 0 and c[g] > 0]
    return max(rates, default=0) * cfg()["budget"]["construction_recovery"]["cost_buffer"]


def derive(gd, world: WorldSnapshot, previous=None):
    c = world.country
    prior = previous or {}
    sol, radicals = c.get("sol"), c.get("radicals")
    delta = sol - prior["sol"] if sol is not None and prior.get("sol") is not None else 0
    growth = radicals - prior["radicals"] if radicals is not None and prior.get("radicals") is not None else 0
    distressed = (delta <= -.1 or (sol is not None and sol < 9)
                  or growth > max(1, (prior.get("radicals") or 0) * .05)
                  or any(s.famine for s in world.states))
    prices = gd.base_prices()
    shortages = {g: shortage(row, row.get("base") or prices.get(g)) for g, row in world.prices.items()}
    cap, used = c.get("innovation_cap"), c.get("innovation")
    innovation_gap = max(0, cap - used) if cap is not None and used is not None else None
    waste, _ = tax_waste_ratio(c.get("tax_waste_amount"), world.states)
    enacting = (c.get("law_enactment") or {}).get("law")
    target = float(profile(world).get("institution_bureaucracy_buffer", 500))
    pending = institutions.pending_bureaucracy(world) if world.institution_details else 0
    next_law = enacting or next((o.key for o in world.options if o.valid or o.support_only), None)
    if any(o.key == next_law and opens_institution(world, o) for o in world.options):
        target += abs(c.get("institution_level_cost") or 0)
    economy = world.laws.get("lawgroup_economic_system")
    reform_cost = 0
    if economy and economy.key == "law_traditionalism":
        reform_cost = max(0, (c.get("bureaucracy_income") or 0) - (c.get("bureaucracy") or 0)
                      - (c.get("institutions") or 0)) / 3
    if next_law == "law_interventionism":
        target += reform_cost
    transfers = {(r["name"], r.get("partner")): r.get("weekly")
                 for r in world.commitments if r["status"] == "pending"}
    if any(not amount(v) or v < 0 for v in transfers.values()):
        raise ValueError("待生效条约费用不可读")
    pending_weekly = sum(transfers.values())
    capacity = max(0, c.get("construction") or 0)
    private = min(capacity, max(0, c.get("private_construction_used") or 0))
    # Investment reimbursement is already in balance. Only price marginal
    # government points. Use the gross bill only with the combined denominator.
    spec = cfg()["budget"]["construction_recovery"]
    unit = material_rate(c)
    if not unit and capacity:
        # With no bill yet, value installed levels at the most expensive
        # unlocked mix. National base points do not consume material inputs.
        from agent.strategy.economy import pm_unlocked
        sector = "building_construction_sector"
        levels = sum(s.buildings[sector].levels for s in world.states if sector in s.buildings)
        laws = {law.key for law in world.laws.values() if law.key}
        mixes = [sum(q * (world.prices.get(g, {}).get("price") or prices[g])
                     for g, q in gd.pms[pm]["inputs"].items())
                 for group in gd.buildings[sector]["pmgs"] for pm in gd.pmgs[group]["pms"]
                 if pm_unlocked(gd, pm, world.researched, laws)]
        if levels and mixes:
            unit = max(mixes) * levels / capacity * spec["cost_buffer"]
    unit = max(spec["min_cost_per_point"] * spec["cost_buffer"],
               unit or spec["unknown_cost_per_point"] * spec["cost_buffer"])
    speed = max([spec["project_points"]] + [r.get("points") or 0 for r in world.government_queue or ()])
    support = {o.key: sum(ig.clout * o.stance.get(ig.name, 0) for ig in world.igs if not ig.marginal)
               for o in world.options}
    unity = fragile_points(world.journal)
    return DerivedFacts(Treasury.read(c), world.date.year * 12 + world.date.month,
                        MappingProxyType(shortages), distressed, delta, growth, innovation_gap, waste,
                        target, pending, pending_weekly, capacity - private, private, unit, speed, enacting, reform_cost,
                        unity if unity is not None else c.get("fragile_unity"), MappingProxyType(support))


def opens_institution(world, option):
    law = world.laws.get(option.group)
    return law is not None and law.key in {"law_no_police", "law_no_schools", "law_no_health_system",
                                          "law_no_home_affairs", "law_no_colonial_affairs"}


def fragile_points(journal):
    for entry in journal.get("journal_entries", ()):
        if entry["key"] == "je_warlord_china":
            for bar in entry.get("bars") or ():
                if any(k in str(bar.get("name")) for k in ("统一", "容错", "失败")):
                    try:
                        return int(float(bar["value"]))
                    except (KeyError, TypeError, ValueError):
                        continue
            return int(float(entry["progress_value"]))
    return None
