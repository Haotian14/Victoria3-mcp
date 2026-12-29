"""Tax policy and prohibitions shared by planning and live validation."""
from agent.observe import TAX_LEVELS, Snapshot
from agent.strategy.config import Decision, cfg, profile
from agent.strategy.facts import Treasury


def emergency(snap):
    return Treasury.read(snap.country).emergency


def can_spend(snap, upfront=0, weekly=0):
    return Treasury.read(snap.country).covers(weekly, upfront)


def action_block(snap: Snapshot, d: Decision, fragile_unity: int | None = None) -> str:
    """全局禁止项。具体资源额度由协调器核验。"""
    text = f"{d.kind} {d.args}".lower()
    if any(k in text for k in ("declarebankruptcy", "bankruptcy", "take_loan", "borrow", "default")):
        return "禁止主动借款/破产/违约"  # 当前策略全部以现金支付，≤4 时也没有例外
    if fragile_unity is not None and fragile_unity <= 4:
        if any(k in text for k in ("revolution", "革命", "start_civil_war")):
            return "脆弱的统一≤4，禁止革命动作"
    spending = d.kind in ("build", "set_institution")
    spending |= d.kind == "subsidy" and d.args.get("on", False)
    spending |= d.kind == "trade_policy" and str(d.args.get("policy", "")).startswith("Subventions")
    spending |= d.kind == "set_pm" and d.args.get("building") in (
        "building_construction_sector", "building_university", "building_government_administration",
        "building_barracks", "building_barrack", "building_naval_base")
    if spending and emergency(snap):
        return "财政紧急模式：停止新增支出"
    if d.kind == "set_tax" and (snap.country.get("legitimacy") or 0) < 60:
        target = d.args.get("level")
        current = snap.tax_level
        if target in TAX_LEVELS and current in TAX_LEVELS and TAX_LEVELS.index(target) > TAX_LEVELS.index(current):
            return "合法性<60，禁止加税"
    if d.kind == "set_tax":
        ceiling = profile(snap).get("tax_ceiling")
        target = d.args.get("level")
        if ceiling in TAX_LEVELS and target in TAX_LEVELS and TAX_LEVELS.index(target) > TAX_LEVELS.index(ceiling):
            return f"财政诊断税级上限 {ceiling}，先削支"
    return ""


def development_tax(snap, facts, last_change, ceiling):
    """A reversible, one-band response to a sustained funding constraint."""
    c = snap.country
    spec = profile(snap).get("development_tax")
    if not spec or not facts or not facts.funding or ceiling not in TAX_LEVELS[2:]:
        return None
    f = facts.funding
    sol, pop, radicals = c.get("sol"), c.get("population"), c.get("radicals")
    grain = snap.prices.get("grain", {})
    if not sol or not pop or radicals is None or not grain.get("base") or not grain.get("price"):
        return None
    leg = c.get("legitimacy") or 0
    radical_share = radicals / pop
    grain_ratio = grain["price"] / grain["base"]
    relief = (sol < spec["relief_sol"] or radical_share > spec["max_radical_share"] + .02 or
              leg < 55 or grain_ratio > spec["max_grain_price"] + .1 or any(s.famine for s in snap.states))
    if snap.tax_level == "Medium" and not relief:
        if (last_change is not None and facts.month - last_change < spec["review_months"]
                or facts.treasury.balance < .12 * c["income"]):
            return "hold"
    if (snap.tax_level != "Low" or relief or sol < spec["min_sol"] or leg < spec["min_legitimacy"]
            or radical_share > spec["max_radical_share"] or grain_ratio > spec["max_grain_price"]
            or facts.sol_change < -.1 or facts.radical_change > .002 * pop
            or (last_change is not None and facts.month - last_change < spec["review_months"])
            or getattr(snap, "wars", None) or getattr(snap, "threatened", False)):
        return None
    # Do not ask people to pay for idle construction, a transient cash
    # fluctuation or a program which still has plenty of unused reserves.
    constrained = (f.current and f.utilization > .97 and f.gap < f.current * .1
                   and f.public_flow < f.planned_public * f.unit and facts.treasury.balance < 0)
    if constrained and (c.get("queue_private") or 0) > 0 and f.private_points > 0:
        return Decision("set_tax", {"level": "Medium"}, "施工满载且持续支出超过正常收入，民生允许恢复中税")
    return None


def decide(snap: Snapshot, facts=None, last_change=None) -> Decision | None:
    c, level = snap.country, snap.tax_level
    if level not in TAX_LEVELS:
        return None
    spec = cfg()["budget"]
    i = TAX_LEVELS.index(level)
    ceiling = profile(snap).get("tax_ceiling", spec["max_tax"])
    leg = c.get("legitimacy") or 0
    treasury = facts.treasury if facts else Treasury.read(c)
    if i > TAX_LEVELS.index(ceiling) or (i > 2 and leg < 60):
        return Decision("set_tax", {"level": ceiling if i > TAX_LEVELS.index(ceiling) else "Medium"},
                        f"税级上限 {ceiling}，合法性 {leg:g}")
    if treasury.emergency:
        if treasury.balance < 0 and i < TAX_LEVELS.index(ceiling) and leg >= (62 if i >= 2 else 60):
            return Decision("set_tax", {"level": TAX_LEVELS[i+1]}, "现金跑道不足，避免借贷")
        return None
    development = development_tax(snap, facts, last_change, ceiling)
    if development == "hold":
        return None
    if development:
        return development
    income = c.get("income") or 0
    distressed = facts.distress if facts else (c.get("sol") or 99) < 9
    if i > 1 and income > 0 and (distressed or treasury.balance > .10 * income or 45 <= leg < 50):
        return Decision("set_tax", {"level": TAX_LEVELS[i-1]},
                        f"民生压力 {distressed}，周结余 {treasury.balance:,.0f}，降低税负")
    return None


def government_wage_level(snap: Snapshot, at_war: bool) -> str:
    """仅财政紧急时压低政府工资，常态保持 Medium。"""
    return "Low" if emergency(snap) else "Medium"
