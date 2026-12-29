"""Pure economic, fiscal and political analysis of a single observation."""
from dataclasses import dataclass, replace
from datetime import date as calendar_date
from math import isfinite
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping

from agent.game import Date
from agent.observe import WorldSnapshot, tax_waste_ratio
from agent.strategy.config import cfg, fallback_route, law_route, profile
from agent.strategy import growth, institutions

if TYPE_CHECKING:
    from agent.strategy.trade_reform import TradeReform

ESSENTIALS = frozenset(("grain", "clothes", "furniture", "wood", "fabric", "groceries", "fish", "meat"))
MATERIALS = frozenset(("wood", "iron", "tools", "fabric"))
RUNWAY = 52  # Reassess weekly, price new liabilities against one year of drawdown.
EXIT_TRADITIONALISM = frozenset(("law_interventionism", "law_agrarianism", "law_laissez_faire"))
NO_INSTITUTION = frozenset(("law_no_police", "law_no_schools", "law_no_health_system",
                            "law_no_home_affairs", "law_no_colonial_affairs",
                            "law_no_social_security", "law_no_workers_rights"))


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
    grain_at_risk: float = 0
    funding: growth.ConstructionFunding | None = None
    previous_prices: Mapping[str, Mapping] | None = None
    reform_target: float = 0.
    reform_basis: tuple[str, int, tuple[str, ...]] | None = None
    trade_reform: "TradeReform | None" = None
    authority_at_risk: float = 0.

    @property
    def expansion_room(self):
        """Free weekly cash in multiples of one full government materials bill."""
        t = self.treasury
        if t.emergency or t.cash < 2 * t.reserve or self.government_capacity <= 0:
            return 0
        available = t.balance - self.pending_weekly + (self.funding.draw if self.funding else 0)
        return max(0, available) / max(1, self.government_capacity * self.unit_cost)

    @property
    def queue_buffer(self):
        if self.funding and self.funding.pressure > .15:
            return min(3, 1 + int(self.funding.pressure * 2))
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


def government_capacity(c):
    """Private construction can temporarily take idle government points."""
    total = max(0, c.get("construction") or 0)
    used = max(0, c.get("private_construction_used") or 0)
    share = c.get("private_allocation")
    if amount(share) and 0 <= share <= 1:
        used = min(used, total * share)
    return max(0, total - used)


def grain_exposure(gd, world):
    """Market grain attributable to serfdom, before throughput modifiers.

    On enactment these subsistence methods disappear. Estimate the exposure
    once, while the old law is active. Never subtract it from post-reform data.
    """
    current = world.laws.get("lawgroup_land_reform")
    if (world.country.get("tag") != "CHI" or not current or current.key != "law_serfdom"
            or (world.country.get("law_enactment") or {}).get("law") != "law_tenant_farmers"):
        return 0
    loss = 0
    for key, method in (("building_subsistence_rice_farm", "pm_serfdom_building_subsistence_rice_farm"),
                        ("building_subsistence_farm", "pm_serfdom")):
        output = gd.pms.get(method, {}).get("outputs", {}).get("grain", 0)
        for state in world.states:
            row = state.buildings.get(key)
            if row and row.levels:
                utilization = row.employment if amount(row.employment) else 1
                loss += output * row.levels * min(1, max(0, utilization))
    return loss


def traditionalism_cost(world):
    """Removing the 25% population discount adds a third of the discounted bill.

    Active institution upkeep is a separate expense and does not lose this discount.
    """
    economy = world.laws.get("lawgroup_economic_system")
    if not economy or economy.key != "law_traditionalism":
        return 0
    c = world.country
    return max(0, (c.get("bureaucracy_income") or 0) - (c.get("bureaucracy") or 0)
               - abs(c.get("institutions") or 0)) / 3


def administrative_goal(world, prior, cost):
    """Provision for a feasible economic reform, even when a different bill hides the list."""
    from agent.strategy.politics import practical_reform

    spec = profile(world)
    horizon = spec.get("reform_planning_months", 0)
    c = world.country
    if (not horizon or cost <= 0 or not all(amount(c.get(k)) for k in
            ("bureaucracy_income", "bureaucracy", "institutions"))):
        return None
    candidates = [law for group, law in (*law_route(world), *fallback_route(world))
                  if group == "lawgroup_economic_system" and law in EXIT_TRADITIONALISM]
    enacting = (c.get("law_enactment") or {}).get("law")
    month = world.date.year * 12 + world.date.month
    government = tuple(sorted(i.name for i in world.igs if i.in_gov))
    if enacting in EXIT_TRADITIONALISM:
        return enacting, month, government
    if not enacting:
        # A fresh list invalidates the previous estimate, even if the new
        # options are all blocked. A petition alone does not establish demand.
        valid = {o.key for o in world.options if o.key in candidates and practical_reform(world, o)}
        return next(((key, month, government) for key in candidates if key in valid), None)
    basis = prior.get("reform_basis")
    if not isinstance(basis, (list, tuple)) or len(basis) != 3:
        return None
    law, observed, members = basis
    if (law in candidates and type(observed) is int and 0 < month - observed <= horizon
            and isinstance(members, (tuple, list)) and tuple(members) == government):
        # Preserve the observation date. Refresh the cost from today's
        # population and institutions, never from the old nominal estimate.
        return law, observed, government
    return None


def last_market(today, prior):
    """Compare consecutive monthly scans only, including the December/January boundary."""
    goods = prior.get("goods")
    if not goods or not isinstance(goods, Mapping):
        return None
    try:
        day = Date.parse(str(prior.get("date")))
        calendar_date(day.year, day.month, day.day)
    except ValueError:
        return None
    if today.months_since(day) != 1:
        return None
    valid = {key: MappingProxyType(row) for key, row in goods.items() if isinstance(row, Mapping)}
    return MappingProxyType(valid) if valid else None


def derive(gd, world: WorldSnapshot, previous=None):
    c = world.country
    prior = previous or {}
    sol, radicals = c.get("sol"), c.get("radicals")
    delta = sol - prior["sol"] if sol is not None and prior.get("sol") is not None else 0
    radical_growth = radicals - prior["radicals"] if radicals is not None and prior.get("radicals") is not None else 0
    distressed = (delta <= -.1 or (sol is not None and sol < 9)
                  or radical_growth > max(1, (prior.get("radicals") or 0) * .05)
                  or any(s.famine for s in world.states))
    prices = gd.base_prices()
    shortages = {g: shortage(row, row.get("base") or prices.get(g)) for g, row in world.prices.items()}
    grain_at_risk = grain_exposure(gd, world)
    grain = world.prices.get("grain", {})
    if grain_at_risk and grain.get("sell") and grain.get("buy"):
        # A narrow surplus still lets the price jump when serfdom ends.
        projected = max(0, grain["sell"] - grain_at_risk)
        cushion = profile(world).get("industrialization", {}).get("reform_grain_supply", 1.15)
        pressure = max(0, 1 - projected / (cushion * grain["buy"]))
        shortages["grain"] = max(shortages["grain"], min(1, pressure * 3))
    cap, used = c.get("innovation_cap"), c.get("innovation")
    innovation_gap = max(0, cap - used) if cap is not None and used is not None else None
    waste, _ = tax_waste_ratio(c.get("tax_waste_amount"), world.states)
    enacting = (c.get("law_enactment") or {}).get("law")
    target = float(profile(world).get("institution_bureaucracy_buffer", 500))
    pending = institutions.pending_bureaucracy(world) if world.institution_details else 0
    next_law = enacting or next((o.key for o in world.options if o.valid or o.support_only), None)
    # During enactment the game no longer lists alternative laws. Continue
    # preparing for the new institution until the old law actually changes.
    current = world.laws.get(gd.laws.get(enacting, {}).get("group")) if enacting else None
    development = profile(world).get("institution_development")
    if ((current and current.key in NO_INSTITUTION and current.key != enacting)
            or any(o.key == next_law and opens_institution(world, o)
                   and not (development and o.key in institutions.SERVICES) for o in world.options)):
        target += abs(c.get("institution_level_cost") or 0)
    reform_cost = traditionalism_cost(world)
    basis = administrative_goal(world, prior, reform_cost)
    reform_target = float(profile(world).get("institution_bureaucracy_buffer", 500)) + reform_cost if basis else 0.
    target = max(target, reform_target)
    if next_law in EXIT_TRADITIONALISM or any(
            o.key in EXIT_TRADITIONALISM and (o.valid or o.support_only) for o in world.options):
        target = max(target, float(profile(world).get("institution_bureaucracy_buffer", 500)) + reform_cost)
    transfers = {(r["name"], r.get("partner")): r.get("weekly")
                 for r in world.commitments if r["status"] == "pending"}
    if any(not amount(v) or v < 0 for v in transfers.values()):
        raise ValueError("待生效条约费用不可读")
    pending_weekly = sum(transfers.values())
    from agent.strategy.trade_reform import planning_quote
    quote, reserved_authority = planning_quote(world, pending_weekly)
    if quote:
        pending_weekly += quote.reserve_weekly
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
    speed = max([spec["project_points"]] + [r.get("points") or 0 for r in world.government_queue or ()])
    treasury = Treasury.read(c)
    public = government_capacity(c)
    funding = growth.estimate(world, treasury, prior, public, unit, speed, pending_weekly, gd=gd)
    if funding:
        public = funding.planned_public
        unit = funding.unit
    else:
        unit = max(spec["min_cost_per_point"] * spec["cost_buffer"],
                   unit or spec["unknown_cost_per_point"] * spec["cost_buffer"])
    support = {o.key: sum(ig.clout * o.stance.get(ig.name, 0) for ig in world.igs if not ig.marginal)
               for o in world.options}
    unity = fragile_points(world.journal, c)
    facts = DerivedFacts(treasury, world.date.year * 12 + world.date.month,
                        MappingProxyType(shortages), distressed, delta, radical_growth, innovation_gap, waste,
                        target, pending, pending_weekly, public, private, unit, speed, enacting, reform_cost,
                        unity, MappingProxyType(support), grain_at_risk,
                        funding, previous_prices=last_market(world.date, prior), reform_target=reform_target,
                        reform_basis=basis, trade_reform=quote, authority_at_risk=reserved_authority)
    service = institutions.preparation(world, facts, prior)
    if service:
        basis, level_cost = service
        goal = float(profile(world)["institution_bureaucracy_buffer"]) + level_cost
        facts = replace(facts, reform_basis=basis, reform_target=goal, bureaucracy_target=max(target, goal))
    return facts


def opens_institution(world, option):
    law = world.laws.get(option.group)
    return law is not None and law.key in NO_INSTITUTION and law.key != option.key


def fragile_points(journal, country=None):
    """Prefer the active journal. Never round a fraction or missing field to zero."""
    def points(raw):
        if isinstance(raw, bool):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return None
        return int(value) if isfinite(value) and value.is_integer() else None

    country = country or {}
    relevant = country.get("tag") == "CHI"
    for entry in (journal or {}).get("journal_entries") or ():
        if entry.get("key") != "je_warlord_china" or entry.get("active") is False:
            continue
        relevant = True
        for bar in entry.get("bars") or ():
            if any(k in str(bar.get("name")).lower() for k in ("统一", "容错", "失败", "unity")):
                value = points(bar.get("value"))
                if value is not None:
                    return value
        value = points(entry.get("progress_value"))
        if value is not None:
            return value
    return points(country.get("fragile_unity")) if relevant else None
