"""Estimate the loss of the Canton System's tax capacity and authority.

The estimate is a change to current receipts. It never credits prospective
trade, investment or administrative upgrades. No commands are issued here.
"""
from __future__ import annotations

from calendar import monthrange
from dataclasses import asdict, dataclass

from agent.strategy import facts
from agent.strategy.config import cfg, profile


# 1.15.3 common/laws/01_trade_policy.txt, 00_bureaucracy.txt and
# 01_economic_system.txt. These modifiers are additive to the original base.
CANTON = "law_canton_system"
EXITS = frozenset(("law_mercantilism", "law_protectionism", "law_free_trade"))
TAX_CAPACITY = .15
AUTHORITY = .25


@dataclass(frozen=True)
class TradeReform:
    law: str
    weekly_loss: float | None
    authority_loss: float | None
    authority_after: float | None
    public_flow_after: float | None
    cash_buffer: float | None
    confidence: str
    tax_source: str
    authority_source: str
    observed_states: int
    affected_states: int
    enacting: bool
    obligated: bool
    imminent: bool
    reserve_weekly: float
    reserve_authority: float
    allowed: bool
    reason: str

    def report(self):
        return asdict(self)


def _key(value):
    return getattr(value, "key", value)


def planning_quote(world, pending):
    """Only prepare authority for a politically attainable or already active measure."""
    if _key(world.laws.get("lawgroup_trade_policy")) != CANTON:
        return None, 0.
    active = (world.country.get("law_enactment") or {}).get("law")
    if active:
        quote = estimate(world, pending_weekly=pending)
        return (quote, quote.reserve_authority) if quote else (None, 0.)
    from agent.strategy import politics

    viable = next((o for o in world.options if o.key in EXITS and politics.practical_reform(world, o)
                   and o.key in politics.policy_laws(world)), None)
    if viable is None:
        return None, 0.
    quote = estimate(world, viable, pending_weekly=pending)
    reserve = 0.
    if (quote and quote.confidence in ("medium", "high") and quote.authority_loss
            and quote.public_flow_after > 0 and quote.cash_buffer >= 0 and not world.wars
            and not world.threatened and facts.Treasury.read(world.country).covers(quote.weekly_loss + pending)):
        reserve = quote.authority_loss
    return quote, reserve


def _tax(world, domestic):
    """Only the portion of used capacity lost after exhausting local slack matters."""
    laws = {_key(law) for law in world.laws.values()}
    usual = TAX_CAPACITY + .25 * ("law_appointed_bureaucrats" in laws) - .25 * ("law_traditionalism" in laws)
    observed = affected = 0
    loss = receipts = 0.
    missing = inferred = False
    for state in world.states:
        if not state.incorporated:
            continue
        cap, usage, paid = state.tax_capacity, state.tax_capacity_usage, state.taxation_revenue
        if not all(facts.amount(n) and n >= 0 for n in (cap, usage, paid)) or (paid and min(cap, usage) == 0):
            missing = True
            continue
        mult = getattr(state, "tax_capacity_mult", None)
        if mult is None:
            mult, inferred = usual, True
        if not facts.amount(mult) or mult <= -1:
            missing = True
            continue
        observed += 1
        receipts += paid
        after = cap * max(0., 1 - TAX_CAPACITY / (1 + mult))
        used = min(cap, usage)
        if paid and after < used:
            affected += 1
            loss += paid * (used - after) / used
    if observed and not missing and (domestic is None or receipts <= domestic + 1):
        return loss, "law_modifiers" if inferred else "states", observed, affected

    # Old year snapshots carry the measured waste amount and the share
    # computed by observe.tax_waste_ratio, but no state-level capacities.
    # Stress all collected tax as if its capacity were fully used.
    c = world.country
    waste, share = c.get("tax_waste_amount"), c.get("tax_waste")
    if (facts.amount(waste) and waste > 0 and facts.amount(share) and 0 < share < 1
            and c.get("tax_waste_source") in (None, "derived_collected_tax_basis")):
        collected = waste * (1 - share) / share
        if domestic is not None and receipts <= collected + 1 and collected <= domestic + 1:
            return collected * TAX_CAPACITY / (1 + usual), "aggregate", observed, affected
    return None, "unknown", observed, affected


def _authority(country):
    # GetPowerDelta is already net of decrees, taxes and movements. It
    # cannot be used as the base to which the removed +25% applies.
    income, mult, base = (country.get("authority_" + key) for key in ("income", "mult", "base"))
    direct = facts.amount(base) and base > 0
    if facts.amount(income) and income > 0 and facts.amount(mult) and mult > -1:
        inferred = income / (1 + mult)
        if direct:
            # The flat modifier can exclude other sources of power. Use the
            # larger estimate and flag material disagreements for inspection.
            source = "checked" if abs(inferred - base) <= .1 * max(inferred, base) else "disputed"
            return max(inferred, base) * AUTHORITY, source
        return inferred * AUTHORITY, "income"
    return (base * AUTHORITY, "base_only") if direct else (None, "unknown")


def _due(world, vote):
    days, chance = vote.get("remaining_days"), vote.get("success")
    today = world.date
    return (vote.get("phase") == "enactment_phase_2" and vote.get("phase_number") == 2
            and facts.amount(chance) and 0 < chance <= 1 and facts.amount(days)
            and 0 <= days <= monthrange(today.year, today.month)[1] - today.day + 1)


def estimate(world, proposed=None, *, committed=False, petition=False, pending_weekly=0.):
    """Quote a proposed law or the current bill when proposed is omitted.

    allowed is a fiscal precondition for new discretionary legislation only.
    An existing bill is monitored, never cancelled or reissued here. Set
    petition/committed only for accepted obligations, not proposed promises.
    The two reserve fields are for one upcoming final vote, never an extra
    charge on top of weekly_loss or a post-enactment penalty.
    """
    c = world.country
    vote = c.get("law_enactment") or {}
    target = _key(proposed) if proposed is not None else vote.get("law")
    if target not in EXITS or _key(world.laws.get("lawgroup_trade_policy")) != CANTON:
        return None
    enacting = vote.get("law") == target
    imminent = enacting and _due(world, vote)
    obligated = bool(committed or petition or any(
        r.get("law") == target and r.get("status") in {"active", "frozen", "at_risk", "unfulfilled"}
        for r in getattr(world, "commitments", ()) or ()))
    income, refund, goods = (c.get(k) for k in ("income", "investment_income", "construction_goods"))
    domestic = income - refund if facts.amount(income) and facts.amount(refund) and 0 <= refund <= income else None
    loss, tax_source, observed, affected = _tax(world, domestic)
    authority_loss, authority_source = _authority(c)
    authority = c.get("authority")
    after = authority - authority_loss if facts.amount(authority) and authority_loss is not None else None
    treasury = facts.Treasury.read(c)
    policy = profile(world).get("construction_finance", {})
    flow = buffer = None
    if (domestic is not None and loss is not None and facts.amount(goods) and 0 <= goods <= treasury.expenses
            and facts.amount(pending_weekly) and pending_weekly >= 0
            and all(facts.amount(c.get(k)) for k in ("money", "balance", "expenses"))):
        # Gross spending already includes current wages, paper and construction.
        # Strip the matching gross materials bill once when measuring the
        # recurrent budget available to construction. Do not add the pool.
        flow = domestic - (treasury.expenses - goods) - pending_weekly - loss
        weeks = max(cfg()["budget"]["emergency_reserve_weeks"], policy.get("cash_weeks", 0))
        buffer = treasury.cash - treasury.expenses * weeks - facts.RUNWAY * max(
            0., loss + pending_weekly - treasury.balance)
    if flow is None or after is None:
        confidence = "unknown"
    elif tax_source == "aggregate" or authority_source in ("disputed", "base_only"):
        confidence = "low"
    elif tax_source == "states" and authority_source == "checked":
        confidence = "high"
    else:
        confidence = "medium"

    # Protect existing commitments with the normal emergency/runway checks.
    # A low collection ratio alone never vetoes a solvent reform.
    if enacting:
        allowed, reason = True, "末阶段临近表决，预留本次改法冲击" if imminent else "已在推行，继续观察检查点"
    elif confidence == "unknown" or authority_source == "disputed":
        allowed, reason = False, "退出广州体制的税收或权威读数缺失或不一致"
    elif flow <= 0 or not treasury.covers(loss + pending_weekly):
        allowed, reason = False, "改革后经常收入不足或国库无法覆盖一年赤字"
    elif obligated:
        allowed, reason = True, "已有履约义务，按实际负担复核并保留财政底线"
    elif confidence == "low":
        allowed, reason = False, "需补齐州级税收和权威读数后再主动提案"
    elif after < 0:
        allowed, reason = False, f"退出广州体制后预计权威 {after:.1f}，先腾出权威"
    elif buffer < 0:
        allowed, reason = False, "退出广州体制后无法维持常规国库缓冲"
    else:
        allowed, reason = True, "州税和权威损失在现有余量内"
    return TradeReform(target, loss, authority_loss, after, flow, buffer, confidence, tax_source,
                       authority_source, observed, affected, enacting, obligated, imminent,
                       (loss or 0.) if imminent else 0., (authority_loss or 0.) if imminent else 0.,
                       allowed, reason)
