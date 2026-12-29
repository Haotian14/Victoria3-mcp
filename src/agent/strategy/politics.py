"""按实际检查点概率、集团立场和政府合法性选择立法或改组。

集团对各项具体法律的支持或反对来自游戏，作为其意识形态偏好的观测。
联盟分歧只用于比较可行的改组方案，不预测游戏的精确合法性。
"""

from __future__ import annotations

from math import comb
from dataclasses import replace

from agent.observe import LawOption, Snapshot, tax_waste_ratio
from agent.strategy import config as strategy_config, institutions
from agent.strategy.allocation import Cost
from agent.strategy.config import Decision, cfg, profile
from agent.strategy.facts import EXIT_TRADITIONALISM, Treasury, amount, fragile_points, opens_institution, traditionalism_cost

PHASES = 3          # 推进几次生效
SETBACKS = 3        # 受阻几次失败
MIN_PROGRESS = .15


def pass_chance(opt: LawOption) -> float:
    """先攒满 PHASES 次推进、而不是先攒满 SETBACKS 次受阻的概率。辩论当作没有进展（只拖时间）；
    有利事件按推进算（它通常提高之后的成功率）。"""
    up = opt.success + opt.advance
    down = opt.stall
    if up <= 0:
        return 0.0
    if down <= 0:
        return 1.0
    p = up / (up + down)
    q = 1 - p
    return sum(comb(PHASES - 1 + k, k) * p ** PHASES * q ** k for k in range(SETBACKS))


def checkpoint_summary(success: float, advance: float) -> str:
    """Report the game's next roll separately from the heuristic ranking score."""
    return f"下个检查点成功 {success:.1%}、有利事件 {advance:.1%}"


def _pcfg(snap: Snapshot) -> dict:
    """通用 politics 参数 + 国家档案覆盖（大清：min_pass 0.35、max_government 3 等）。"""
    p = dict(cfg()["politics"])
    p.update(profile(snap).get("politics") or {})
    p["ruler_ig"] = snap.country.get("ruler_ig") or profile(snap).get("ruler_ig", "")
    records = getattr(snap, "commitments", ())
    p["committed_laws"] = {r["law"] for r in records if r["status"] == "active"}
    p["obligated_laws"] = {r["law"] for r in records if r["status"] in ("frozen", "at_risk", "unfulfilled")}
    return p


def _gov_limit(snap: Snapshot, p: dict) -> int:
    """政府规模上限按权力分配法律走：独裁 1（+基础 1=2），寡头/技术治国 3。"""
    law = snap.laws.get("lawgroup_distribution_of_power")
    key = (law.key if law else "") or ""
    limits = p.get("government_limits") or {}
    return int(limits.get(key, p.get("max_government", 3)))


def fallback_threshold(snap: Snapshot) -> int:
    return int(_pcfg(snap).get("fallback_after_months", 24))


def fallback_min_pass(snap: Snapshot) -> float:
    return float(_pcfg(snap).get("fallback_min_pass", 0.15))


def fallback_ready(snap: Snapshot, months: int) -> bool:
    """连续 months 个月没有法律可推后，才允许降门槛兜底。"""
    return months >= fallback_threshold(snap)


def _need(opt: LawOption, p: dict, fallback: bool) -> float:
    if fallback:
        return float(p.get("fallback_min_pass", 0.15))
    override = (p.get("law_min_pass") or {}).get(opt.key)
    threshold = float(override) if override is not None else float(p["min_pass"])
    if opt.key in set(p.get("committed_laws", ())) | set(p.get("obligated_laws", ())):
        threshold = min(threshold, float(p.get("committed_min_pass", .15)))
    return threshold


def _chance_ok(opt: LawOption, p: dict, fallback: bool) -> bool:
    """正常门槛是 min_pass；law_min_pass 可对关键法单独降门槛（如农本 30%）；
    兜底法再用 fallback_min_pass。0% 的法永远不推。"""
    chance = pass_chance(opt)
    up = opt.success + opt.advance
    if opt.success <= 0 or chance < .10 or opt.stall >= .70 or up < .025:
        return False
    if (fallback and opt.key in p.get("slow_reforms", {}) and opt.success >= .08 and opt.stall < .35
            and chance >= p["slow_reforms"][opt.key]):
        return True
    if up < MIN_PROGRESS and opt.stall > opt.success:
        if not (opt.key == "law_tenant_farmers" and opt.success >= .08 and opt.stall <= .25
                and chance >= _need(opt, p, fallback)):
            return False
    if chance >= _need(opt, p, False):
        return True
    if not fallback:
        return False
    return opt.key in set(p.get("fallback_laws") or ()) and chance >= _need(opt, p, True)


def practical_reform(snap: Snapshot, opt: LawOption) -> bool:
    """A politically actionable bill can justify preparing its administrative capacity."""
    p = _pcfg(snap)
    return bool(opt.valid and amount(opt.success) and opt.success > 0 and
                _chance_ok(_pressure(snap, opt, p), p, True))


def _pressure(snap, opt, p):
    """Estimate how much opposition could become active once enactment starts.

    Follow 1.15.3 negotiation_values.txt's max(observed, adjusted opposition).
    The game reports approval after enactment, not the temporary change during
    it. Use this as a downside scenario, never as a replacement for live odds.
    """
    if opt.group not in p.get("approval_risk_groups", ()):
        return opt
    opposition = 0
    for ig in snap.igs:
        if ig.marginal or opt.stance.get(ig.name) != -1 or not amount(ig.clout):
            continue
        # NPolitics defines approval bands and the corresponding stall weights.
        approval = opt.projected_approval.get(ig.name)
        if ig.name in opt.radicalizers:
            weight = 1.5
        elif not amount(approval):
            continue
        elif approval <= -10:
            weight = 1.5
        elif approval <= -5:
            weight = 1.
        elif approval < 5:
            weight = .5
        else:
            continue
        opposition += ig.clout * weight
    stall = min(1., opposition)
    if stall <= opt.stall:
        return opt
    success = min(opt.success, 1 - stall)
    advance = max(0, opt.advance - (stall - opt.stall))
    return replace(opt, success=success, advance=advance, stall=stall,
                   debate=max(0, 1 - success - advance - stall))


def should_stop(progress: dict) -> bool:
    success, advance = progress.get("success"), progress.get("advance")
    if (progress.get("setbacks") or 0) < 2 or success is None or advance is None:
        return False
    return success + advance < MIN_PROGRESS or (success < .03 and (progress.get("stall") or 0) > .65)


def law_cost(snap: Snapshot, opt: LawOption) -> Cost:
    """The same reservation applies to ordinary bills and civil petitions."""
    bureaucracy = weekly = 0
    if opens_institution(snap, opt):
        bureaucracy = abs(snap.country.get("institution_level_cost") or 0) or None
    if opt.key in EXIT_TRADITIONALISM:
        system = snap.laws.get("lawgroup_economic_system")
        if system and system.key == "law_traditionalism":
            measured = all(amount(snap.country.get(k)) for k in ("bureaucracy_income", "bureaucracy"))
            bureaucracy = traditionalism_cost(snap) if measured else None
    if opt.key == "law_professional_army":
        army = snap.laws.get("lawgroup_army_model")
        if army and army.key == "law_peasant_levies":
            goods = snap.country.get("military_goods")
            weekly = goods / 9 if amount(goods) else None
    return Cost(bureaucracy=bureaucracy, weekly=weekly)


def institution_block(snap: Snapshot, opt: LawOption) -> str:
    """在邀请集团和购买条约之前，也要核对改革的行政成本。"""
    spec = profile(snap)
    if not spec.get("guard_new_institutions"):
        return ""
    new = opens_institution(snap, opt)
    economy = snap.laws.get("lawgroup_economic_system")
    leaving = opt.key in EXIT_TRADITIONALISM and economy and economy.key == "law_traditionalism"
    if not new and not leaving:
        return ""
    capacity = snap.country.get("bureaucracy")
    pending = institutions.pending_bureaucracy(snap) if snap.institution_details else 0
    if not amount(capacity) or pending is None:
        return "可用官僚或在途机构成本不可读"
    required = pending + spec.get("institution_bureaucracy_buffer", 500)
    if new:
        cost = snap.country.get("institution_level_cost")
        if not amount(cost) or not cost:
            return "新机构所需官僚不可读"
        required += abs(cost)
        # Do not spend the reserve earmarked for a viable economic reform on
        # an easier, unrelated institution. Avoid reserving for impossible bills.
        if any(o.key in EXIT_TRADITIONALISM and practical_reform(snap, o)
               for o in getattr(snap, "options", ())):
            required += traditionalism_cost(snap)
    elif leaving:
        if not amount(snap.country.get("bureaucracy_income")):
            return "退出传统主义所需官僚不可读"
        required += traditionalism_cost(snap)
    if capacity < required:
        return f"改革需官僚余量{required:,.0f}，当前{capacity:,.0f}"
    if new and opt.key in institutions.SERVICES and spec.get("institution_development"):
        c = snap.country
        if (c.get("institutions") and not snap.institution_details) or any(
                row.changing is not False for row in (snap.institution_details or {}).values()):
            return "已有机构投入或调整状态待复核"
        treasury = Treasury.read(c)
        if treasury.emergency or treasury.balance <= 0:
            return "国库或周结余不足以承担额外行政负担"
        waste = c.get("tax_waste")
        if "tax_waste_amount" in c and snap.states:
            waste, _ = tax_waste_ratio(c["tax_waste_amount"], snap.states)
        if ("tax_waste" in c or ("tax_waste_amount" in c and snap.states)) and (
                not amount(waste) or not 0 <= waste <= spec["institution_gate"]["max_tax_waste"]):
            return "税收浪费过高或不可核验"
    return ""


def targets(snap: Snapshot | None = None) -> list[tuple[str, str]]:
    """法律路线：优先用国家专属路线（strategy.json 的 country_profiles）。"""
    route = cfg()["law_route"] if snap is None else strategy_config.law_route(snap)
    return [(g, law) for g, law in route if snap is None or forward_only(snap, g, law)]


def policy_laws(snap: Snapshot, options=None) -> set[str]:
    """Observing a petition or a compromise does not put it on the reform agenda."""
    agenda = {law for group, law in (*strategy_config.law_route(snap), *strategy_config.fallback_route(snap))
              if forward_only(snap, group, law)}
    sensitive = _pcfg(snap).get("approval_risk_groups", ())
    # NPolitics.POWERFUL_IG_THRESHOLD. An ordinary loss of approval is not
    # radicalization: only the game's explicit warning can trigger this guard.
    powerful = {ig.name for ig in snap.igs if not ig.marginal and amount(ig.clout) and ig.clout >= .20}
    for opt in getattr(snap, "options", ()) if options is None else options:
        if opt.group in sensitive and not powerful.isdisjoint(opt.radicalizers):
            agenda.discard(opt.key)
    return agenda


def forward_only(snap, group, law):
    """Never let a fallback law reverse a more advanced law in the same group."""
    active = snap.laws.get(group)
    if not active:
        return True
    if group == "lawgroup_distribution_of_power" and law == "law_wealth_voting" and active.key in (
            "law_landed_voting", "law_single_party_state"):
        return False  # An alternative to autocracy, not a change to an existing franchise.
    order = {
        "lawgroup_trade_policy": ("law_mercantilism", "law_protectionism", "law_free_trade"),
        "lawgroup_land_reform": ("law_tenant_farmers", "law_peasant_proprietorship", "law_homesteading",
                                 "law_commercialized_agriculture"),
        "lawgroup_economic_system": ("law_agrarianism", "law_interventionism", "law_laissez_faire"),
        "lawgroup_taxation": ("law_per_capita_based_taxation", "law_proportional_taxation", "law_graduated_taxation"),
        "lawgroup_distribution_of_power": ("law_oligarchy", "law_landed_voting", "law_wealth_voting",
                                            "law_census_voting", "law_universal_suffrage", "law_labour_suffrage"),
        "lawgroup_labour_associations": ("law_guild_system", "law_combination_acts", "law_anti_strike_laws",
                                          "law_right_to_associate"),
        "lawgroup_church_and_state": ("law_freedom_of_conscience", "law_total_separation"),
        "lawgroup_education_system": ("law_religious_schools", "law_private_schools", "law_public_schools"),
    }.get(group, ())
    return law not in order or active.key not in order or order.index(law) >= order.index(active.key)


def with_support(opt, gain):
    """Preview only. Use fresh game probabilities before actually enacting."""
    success = min(1 - opt.stall, opt.success + gain)
    advance = max(opt.advance, 2 * success - opt.stall)
    advance = min(advance, 1 - opt.stall - success)
    return replace(opt, success=success, advance=advance,
                   debate=max(0, 1 - opt.stall - success - advance))


def guard_fragile_unity(targets: list[tuple[str, str]], points: int | None) -> list[tuple[str, str]]:
    """废君主制本身消耗一点，后续事件还可能再扣一点。仅余一点时也暂停权力重组。"""
    if points is not None and points <= 2:
        targets = [(g, law) for g, law in targets if g != "lawgroup_governance_principles"
                   or law in ("law_monarchy", "law_social_monarchy")]
    if points is not None and points <= 1:
        banned = {"lawgroup_distribution_of_power", "lawgroup_governance_principles"}
        return [(g, law) for g, law in targets if g not in banned]
    return targets


def commitment_target(snap: Snapshot, options: list[LawOption], blocked=None, rank=7) -> LawOption | None:
    """路线首个未完成法律只缺支持时，先用条约补支持，不跳去先推警察等后项。"""
    spec = (profile(snap).get("diplomacy") or {}).get("law_commitment") or {}
    allowed = set(spec.get("laws") or ())
    first_group = None
    choices = []
    for group, key in targets(snap):
        current = snap.laws.get(group)
        if current is None or current.key == key:
            continue
        if first_group is not None and group != first_group:
            break
        first_group = group
        if key not in allowed:
            break
        if (blocked or {}).get("treaty-law:" + key, 0) > snap.date.year * 12 + snap.date.month:
            continue
        opt = next((o for o in options if o.key == key), None)
        if opt and not institution_block(snap, opt) and opt.support_only:
            # Only pay for an otherwise inaccessible proposal. A bill already
            # available to us keeps its observed odds and stop-loss policy.
            gain = .05 * max(0, rank - (snap.country.get("rank") or 6))
            projected = with_support(opt, gain)
            if (projected.success + projected.advance >= MIN_PROGRESS and projected.stall < .55
                    and pass_chance(projected) >= .20):
                choices.append(projected)
    return max(choices, key=lambda o: (pass_chance(o), -o.stall), default=None)


def candidates(snap: Snapshot, options: list[LawOption], enacting: str | None,
               fallback: bool = False) -> list[Decision]:
    """可推、且通过率达标的路线法律。fallback=True 时，关键法门槛降到 fallback_min_pass。"""
    if enacting or (snap.country.get("legitimacy") is not None and snap.country["legitimacy"] < 25):
        return []
    p = _pcfg(snap)
    out: list[Decision] = []
    agenda = policy_laws(snap, options)
    by_key = {}
    for opt in options:
        current = snap.laws.get(opt.group)
        if (current is None or current.key == opt.key or not opt.valid or institution_block(snap, opt)
                or opt.key not in agenda):
            continue
        scenario = _pressure(snap, opt, p)
        if not _chance_ok(scenario, p, fallback):
            continue
        by_key[opt.key] = scenario
        chance = pass_chance(scenario)
        tag = ("（生效承诺）" if opt.key in p.get("committed_laws", ()) else "（兜底）") if chance < float(p["min_pass"]) else ""
        if scenario.stall > opt.stall:
            tag += f"，集团认可变化后受阻压力可达 {scenario.stall:.1%}"
        out.append(Decision("enact_law", {"law": opt.key},
                            f"{opt.group}：{current.name} → {opt.name}，"
                            f"{checkpoint_summary(opt.success, opt.advance)}{tag}", chance))
    route = {key: i for i, (_, key) in enumerate(targets(snap))}
    if fallback:
        route = {law: i for i, law in enumerate(p.get("fallback_laws", ()))}
    secondary = p.get("secondary_reforms", {})

    def merit(d):
        opt = by_key[d.args["law"]]
        support = sum(ig.clout * opt.stance.get(ig.name, 0) for ig in snap.igs if not ig.marginal)
        speed = opt.success + .5 * opt.advance
        return (d.score + .55 * speed - .8 * opt.stall + .3 * support
                + .65 / (1 + route.get(opt.key, 99)) + .25 * (opt.key in p["committed_laws"]))
    # Keep the secondary option in the ledger in case its preferred bill is
    # cooling down. A viable primary election always retains priority.
    out.sort(key=lambda d: (secondary.get(d.args["law"]) not in by_key, merit(d)), reverse=True)
    # Keep non-institution reforms and treaty commitments in their slots.
    # Otherwise an easier police bill can consume the full school reserve.
    if profile(snap).get("institution_development"):
        obligations = p["committed_laws"] | p["obligated_laws"]
        slots = [i for i, d in enumerate(out) if d.args["law"] not in obligations
                 and opens_institution(snap, by_key[d.args["law"]])]
        ranked = sorted((out[i] for i in slots), key=lambda d: institutions.service_need(snap, d.args["law"]),
                        reverse=True)
        for i, candidate in zip(slots, ranked):
            out[i] = candidate
    return out


def coalition_fit(ig, government, options):
    """Clout-weighted agreement on the observed reform agenda. Neutral votes add no evidence."""
    weight = sum(member.clout for member in government) * len(options)
    if not weight:
        return 0.
    votes = sum(member.clout * opt.stance.get(member.name, 0) * opt.stance.get(ig.name, 0)
                for opt in options for member in government)
    return votes / weight


def _recover_single_party(snap, gov, limit, p):
    """1893.11–1905.10: one weak IG with 0–8 legitimacy could not legislate.

    Add one intact political party (or unaffiliated IG). The live game is the
    judge of the resulting legitimacy. Never expel an incumbent in this probe.
    """
    c = snap.country
    power = snap.laws.get("lawgroup_distribution_of_power")
    ruler, legitimacy = c.get("ruler_ig"), c.get("legitimacy")
    if (not p.get("recover_weak_cabinet") or not amount(legitimacy) or not 0 <= legitimacy < 25
            or not power or power.key not in ("law_census_voting", "law_wealth_voting",
                                               "law_landed_voting", "law_universal_suffrage")
            or len(gov) != 1 or limit < 2 or not amount(gov[0].clout) or not 0 < gov[0].clout < .2
            or not ruler or not any(g.name == ruler for g in snap.igs)
            or any(g.party is None for g in snap.igs) or gov[0].insurrectionary is not False
            or getattr(snap, "wars", None) != () or snap.threatened or c.get("conflict")
            or c.get("law_enactment") or snap.commitments):
        return None
    unity = fragile_points(snap.journal, c)
    if (unity is not None and unity <= 1) or (unity is None and "je_warlord_china" in (snap.journal_keys or ())):
        return None
    if gov[0].party and any(not g.in_gov and g.party == gov[0].party for g in snap.igs):
        return None
    choices = []
    for lead in snap.igs:
        if lead.in_gov or not amount(lead.clout) or lead.clout < max(.20, 2 * gov[0].clout):
            continue
        group = [g for g in snap.igs if lead.party and g.party == lead.party] or [lead]
        if len(gov) + len(group) > limit or any(
                g.in_gov or g.marginal or g.insurrectionary is not False or not amount(g.approval)
                or g.approval <= -10 or not amount(g.clout) or g.clout <= 0 for g in group):
            continue
        choices.append(group)
    if not choices:
        return None
    party = max(choices, key=lambda group: (any(g.name == ruler for g in group), sum(g.clout for g in group)))
    names = "、".join(g.name for g in party)
    total = sum(g.clout for g in party)
    members = sorted(g.index for g in (*gov, *party))
    return Decision("reform_government", dict(members=members, add=names, emergency_cabinet=True),
                    f"合法性 {legitimacy:.0f}，{gov[0].name}单独执政仅占 {gov[0].clout:.1%}，"
                    f"保留原内阁并邀请{names}（影响力 {total:.1%}），下月核对合法性", total)


def reform(snap: Snapshot, options: list[LawOption], enacting: str | None,
           fallback: bool = False, *, stall: int = 0) -> Decision | None:
    """路线上排在最前、只差支持者的目标：拉一个支持它的在野集团进政府。
    低合法性时，先修复只有一个弱势集团的内阁，再检查超员与联盟分歧。"""
    p = _pcfg(snap)
    if not snap.igs:
        return None
    # The petition locks the cabinet. Removing its sponsor would immediately
    # fail the request even if the requested bill were already in progress.
    from agent.strategy.petitions import ENTRIES
    if (ENTRIES.intersection(getattr(snap, "journal_keys", None) or ())
            or any(e.get("key") in ENTRIES and e.get("active") is not False
                   for e in getattr(snap, "journal", {}).get("journal_entries", ()))):
        return None
    agenda = policy_laws(snap, options)
    options = [o for o in options if o.key in agenda]
    # 立法进行中也可以改组政府（实测游戏允许），但不要另起一条法律；
    # 这里只做超限/合法性修复，options 为空时自然不会加支持者。
    gov = [ig for ig in snap.igs if ig.in_gov]
    legit = snap.country.get("legitimacy") or 0.0
    limit = _gov_limit(snap, p)
    if not enacting and legit < 25 and len(gov) == 1:
        return _recover_single_party(snap, gov, limit, p)
    protected = {p.get("ruler_ig") or ""} | set(p.get("protected_igs") or ())
    removable = [ig for ig in gov if ig.name not in protected]
    # 独裁制上限 1（总 2）：多一个集团就 −20 合法性，且意识形态惩罚 ×1.6
    if len(gov) > limit and removable:
        smallest = min(removable, key=lambda ig: ig.clout)
        members = sorted(ig.index for ig in gov if ig.index != smallest.index)
        return Decision("reform_government", {"members": members, "add": f"移除{smallest.name}"},
                        f"政府 {len(gov)} 个集团超过上限 {limit}（{smallest.name} 影响力 "
                        f"{smallest.clout:.0%}），规模惩罚会压低合法性", score=-smallest.clout)
    if legit < p.get("min_legitimacy_recover", 50) and len(gov) > 1 and removable:
        smallest = min(removable, key=lambda ig: ig.clout)
        members = sorted(ig.index for ig in gov if ig.index != smallest.index)
        return Decision("reform_government", {"members": members, "add": f"移除{smallest.name}"},
                        f"合法性 {legit:.0f} 过低（非法政府），移除影响力最小的在朝集团 "
                        f"{smallest.name}（{smallest.clout:.0%}）", score=-smallest.clout)
    if enacting or candidates(snap, options, None, fallback):
        return None
    if legit < p["min_legitimacy_to_add"]:
        return None
    rotate = len(gov) == limit and stall >= p.get("coalition_after_months", 10**6)
    if len(gov) >= limit and not rotate:
        return None
    if rotate:
        # A successful agrarian coalition need not occupy the only available
        # cabinet seat forever. Preserve the ruler, never remove an active
        # supporter, and require a real replacement before dismantling it.
        land = snap.laws.get("lawgroup_land_reform")
        if land and land.key != "law_serfdom":
            removable = [ig for ig in gov if ig.name != p.get("ruler_ig")]
    for opt in options:
        if not forward_only(snap, opt.group, opt.key) or institution_block(snap, opt):
            continue
        opt = _pressure(snap, opt, p)
        if not (opt.support_only or (opt.valid and not _chance_ok(opt, p, fallback))):
            continue
        backers = [ig for ig in snap.igs if not ig.in_gov and not ig.marginal and ig.insurrectionary is not True
                   and ig.clout >= p["min_clout_to_add"] and opt.stance.get(ig.name, 0) > 0]
        # Peasant support is valuable even when initial opposition is high.
        # Inviting an IG is a reversible probe, it does not commit to a bill.
        viable = [ig for ig in backers if _chance_ok(with_support(opt, ig.clout), p, fallback)
                  or (opt.key == "law_tenant_farmers" and ig.name in protected
                      and ig.clout >= .07 and opt.stall < .4)]
        if not viable:
            continue
        retained = gov
        if rotate:
            leaving = [ig for ig in removable if opt.stance.get(ig.name, 0) <= 0]
            if not leaving:
                continue
            remove = min(leaving, key=lambda ig: (opt.stance.get(ig.name, 0), ig.clout))
            retained = [ig for ig in gov if ig.index != remove.index]
            viable = [ig for ig in viable if ig.clout + .07 >= remove.clout and
                      coalition_fit(ig, retained, options) >= -.45]
            if not viable:
                continue
        def value(ig):
            return ig.clout * (1 + .02 * (ig.approval or 0) + .35 * coalition_fit(ig, retained, options))

        best = max(viable, key=value)
        members = sorted(ig.index for ig in retained) + [best.index]
        return Decision("reform_government", {"members": members, "add": best.name},
                        f"{opt.name} 缺支持（推进 {opt.success + opt.advance:.0%} / 受阻 {opt.stall:.0%}），"
                        f"邀请{best.name}入阁，影响力 {best.clout:.0%}，议程一致度 {coalition_fit(best, retained, options):.0%}", value(best))
    return None
