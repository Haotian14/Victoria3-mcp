"""按实际检查点概率、集团立场和政府合法性选择立法或改组。

集团对各项具体法律的支持或反对来自游戏，作为其意识形态偏好的观测。
联盟分歧只用于比较可行的改组方案，不预测游戏的精确合法性。
"""

from __future__ import annotations

from math import comb
from dataclasses import replace

from agent.observe import LawOption, Snapshot
from agent.strategy import config as strategy_config
from agent.strategy.config import Decision, cfg, profile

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


def _pcfg(snap: Snapshot) -> dict:
    """通用 politics 参数 + 国家档案覆盖（大清：min_pass 0.35、max_government 3 等）。"""
    p = dict(cfg()["politics"])
    p.update(profile(snap).get("politics") or {})
    p["ruler_ig"] = profile(snap).get("ruler_ig", "")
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
    if chance < .10 or opt.stall >= .70 or up < .025 or (up < MIN_PROGRESS and opt.stall > opt.success):
        return False
    if chance >= _need(opt, p, False):
        return True
    if not fallback:
        return False
    return opt.key in set(p.get("fallback_laws") or ()) and chance >= _need(opt, p, True)


def should_stop(progress: dict) -> bool:
    success, advance = progress.get("success"), progress.get("advance")
    if (progress.get("setbacks") or 0) < 2 or success is None or advance is None:
        return False
    return success + advance < MIN_PROGRESS or (success < .03 and (progress.get("stall") or 0) > .65)


def institution_block(snap: Snapshot, opt: LawOption) -> str:
    """新机构不是免费的兜底法：先有足够全国官僚，再开始制定。"""
    empty = {'law_no_police', 'law_no_schools', 'law_no_health_system',
             'law_no_home_affairs', 'law_no_colonial_affairs'}
    current = snap.laws.get(opt.group)
    if current is None or current.key not in empty or current.key == opt.key:
        return ''
    if not profile(snap).get('guard_new_institutions', False):
        return ''
    capacity, cost = snap.country.get('bureaucracy'), snap.country.get('institution_level_cost')
    if capacity is None or cost is None:
        return '新机构所需官僚不可读'
    required = abs(float(cost)) + float(profile(snap).get('institution_bureaucracy_buffer', 500))
    return f'新机构需官僚余量{required:,.0f}，当前{capacity:,.0f}' if capacity < required else ''


def targets(snap: Snapshot | None = None) -> list[tuple[str, str]]:
    """法律路线：优先用国家专属路线（strategy.json 的 country_profiles）。"""
    route = cfg()["law_route"] if snap is None else strategy_config.law_route(snap)
    return [(g, law) for g, law in route]


def guard_fragile_unity(targets: list[tuple[str, str]], points: int | None) -> list[tuple[str, str]]:
    """攻略：脆弱的统一 ≤1 点时不要碰政体/权力分配（君主制或法团国家的改动会再 −1，
    直接进军阀时代）。distribution_of_power 与 governance_principles 都跳过。"""
    if points is not None and points <= 1:
        banned = {"lawgroup_distribution_of_power", "lawgroup_governance_principles"}
        return [(g, law) for g, law in targets if g not in banned]
    return targets


def commitment_target(snap: Snapshot, options: list[LawOption]) -> LawOption | None:
    """路线首个未完成法律只缺支持时，先用条约补支持，不跳去先推警察等后项。"""
    spec = (profile(snap).get("diplomacy") or {}).get("law_commitment") or {}
    allowed = set(spec.get("laws") or ())
    for group, key in targets(snap):
        current = snap.laws.get(group)
        if current is None or current.key == key:
            continue
        if key not in allowed:
            return None  # 不能跳过佃农等前置直接承诺经济干预
        opt = next((o for o in options if o.key == key), None)
        if opt and not institution_block(snap, opt) and (opt.support_only or (opt.valid and not _chance_ok(opt, _pcfg(snap), False))):
            projected = replace(opt, success=opt.success + .05)
            if (projected.success + projected.advance >= MIN_PROGRESS and projected.stall < .55
                    and pass_chance(projected) >= .20):
                return projected
        return None
    return None


def candidates(snap: Snapshot, options: list[LawOption], enacting: str | None,
               fallback: bool = False) -> list[Decision]:
    """可推、且通过率达标的路线法律。fallback=True 时，关键法门槛降到 fallback_min_pass。"""
    if enacting or (snap.country.get("legitimacy") is not None and snap.country["legitimacy"] < 25):
        return []
    p = _pcfg(snap)
    out: list[Decision] = []
    for opt in options:
        current = snap.laws.get(opt.group)
        if current is None or current.key == opt.key or not opt.valid or institution_block(snap, opt):
            continue
        chance = pass_chance(opt)
        if not _chance_ok(opt, p, fallback):
            continue
        tag = ("（生效承诺）" if opt.key in p.get("committed_laws", ()) else "（兜底）") if chance < float(p["min_pass"]) else ""
        out.append(Decision("enact_law", {"law": opt.key},
                            f"{opt.group}：{current.name} → {opt.name}，预计通过率 {chance:.0%}{tag}", chance))
    route = {key: i for i, (_, key) in enumerate(targets(snap))}
    if fallback:
        route = {law: i for i, law in enumerate(p.get("fallback_laws", ()))}
    by_key = {o.key: o for o in options}

    def merit(d):
        opt = by_key[d.args["law"]]
        support = sum(ig.clout * opt.stance.get(ig.name, 0) for ig in snap.igs if not ig.marginal)
        speed = opt.success + .5 * opt.advance
        return (d.score + .55 * speed - .8 * opt.stall + .3 * support
                + .65 / (1 + route.get(opt.key, 99)) + .25 * (opt.key in p["committed_laws"]))
    out.sort(key=merit, reverse=True)
    return out


def coalition_fit(ig, government, options):
    """Clout-weighted agreement on the observed reform agenda. Neutral votes add no evidence."""
    weight = sum(member.clout for member in government) * len(options)
    if not weight:
        return 0.
    votes = sum(member.clout * opt.stance.get(member.name, 0) * opt.stance.get(ig.name, 0)
                for opt in options for member in government)
    return votes / weight


def reform(snap: Snapshot, options: list[LawOption], enacting: str | None,
           fallback: bool = False) -> Decision | None:
    """路线上排在最前、只差支持者的目标：拉一个支持它的在野集团进政府。
    合法性太低（游戏提示“非法政府”）时，先移除影响力最小的在朝集团，别再加人。"""
    p = _pcfg(snap)
    if not snap.igs:
        return None
    # 立法进行中也可以改组政府（实测游戏允许），但不要另起一条法律；
    # 这里只做超限/合法性修复，options 为空时自然不会加支持者。
    gov = [ig for ig in snap.igs if ig.in_gov]
    legit = snap.country.get("legitimacy") or 0.0
    limit = _gov_limit(snap, p)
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
    if candidates(snap, options, None, fallback):
        return None
    if len(gov) >= limit or legit < p["min_legitimacy_to_add"]:
        return None
    for opt in options:
        if not (opt.support_only or (opt.valid and not _chance_ok(opt, p, fallback))):
            continue
        backers = [ig for ig in snap.igs if not ig.in_gov and not ig.marginal
                   and ig.clout >= p["min_clout_to_add"] and opt.stance.get(ig.name, 0) > 0]
        viable = [ig for ig in backers
                  if _chance_ok(replace(opt, success=opt.success + ig.clout), p, fallback)]
        if not viable:
            continue
        def value(ig):
            return ig.clout * (1 + .02 * (ig.approval or 0) + .35 * coalition_fit(ig, gov, options))

        best = max(viable, key=value)
        members = sorted(ig.index for ig in gov) + [best.index]
        return Decision("reform_government", {"members": members, "add": best.name},
                        f"{opt.name} 缺支持（推进 {opt.success + opt.advance:.0%} / 受阻 {opt.stall:.0%}），"
                        f"邀请{best.name}入阁，影响力 {best.clout:.0%}，议程一致度 {coalition_fit(best, gov, options):.0%}", value(best))
    return None
