"""Journal objectives. Produce evidence and targets, never direct game calls."""
from __future__ import annotations

from collections.abc import Mapping
from math import ceil

from agent.strategy import journal_crises, journal_objectives, journal_urbanization
from agent.strategy.config import profile
from agent.strategy.journal_conditions import (Check, Conditions, RANKINGS, VOTING, effects, factors, integer,
                                               law_alternatives, nodes, number, recognition_contact, text)
from agent.strategy.journal_tracker import gap


PETITIONS = {"je_government_petition", "je_government_petition_negotiation_version",
             "je_government_petition_negotiation_version_b"}
IMPORTS = {f"je_set_up_{g}_import": g for g in ("paper", "steel", "grain")}
QING_CRISIS = {"je_heavenly_kingdom_main", "je_taiping", "je_taiping_revolution", "je_boxer_rebellion"}
SPECIAL = PETITIONS | set(IMPORTS) | QING_CRISIS | {
    "je_chinese_missions", "je_opium_obsession", "je_warlord_china", "je_earn_recognition", "je_krakatoa",
    "je_urbanization_events_1", "je_urbanization_events_2", "je_negotiate_sol", "je_negotiate_taxes",
}
BUTTON_RISKS = {"add_radicals": "增加激进派", "change_relations": "改变外交关系",
                "trigger_event": "触发后续事件", "add_modifier": "增加修正",
                "add_infamy": "增加恶名", "change_country": "切换国家",
                "create_diplomatic_play": "发起外交博弈", "add_money": "改变国库",
                "add_loyalists": "改变效忠派数量", "set_variable": "改变事件状态"}


def _live_outcomes(raw):
    return [dict(conditions=text(item.get("conditions"), 320), effect=text(item.get("effect"), 240),
                 timeout=item.get("timeout") is True, historical=item.get("historical") is True)
            for item in raw.get("outcomes") or () if isinstance(item, Mapping)]


def _outcomes(gd, world, raw, spec, row, library):
    """Keep positive, negative, timeout and faction-dependent paths separate."""
    check = Conditions(gd, world, raw, spec, row["progress"])
    targets = set()
    row["progressing"] = raw.get("progressing")
    row["can_timeout"] = raw.get("can_timeout")
    row["can_conclude_regular"] = raw.get("can_conclude_regular")
    row["progress_factors"] = list(factors(check, spec, library))
    for factor in row["progress_factors"]:
        if factor["missing"]:
            gap(row, "observation", ", ".join(factor["missing"][:4]), "进度影响仅有部分可核验，不能据此推算净增量")
    if spec.get("is_progressing"):
        advancing = check.evaluate(spec["is_progressing"])
        row["progress_check"] = dict(met=advancing.met, facts=list(advancing.facts), missing=list(advancing.missing))
        if advancing.met is False:
            targets.update(advancing.targets)
        if advancing.met is None:
            gap(row, "observation", ", ".join(advancing.missing[:4]), "日志推进前置未完全核验")
    row["outcomes"] = []
    row["failure_cost"] = []
    row["live_outcomes"] = live = _live_outcomes(raw)
    good = []
    for path in spec.get("outcomes", ()):
        kind = path.get("kind", "other")
        goal, effect = text(path.get("goal"), 240), text(path.get("summary"))
        result = check.evaluate(path["trigger"]) if path.get("trigger") else None
        if kind == "complete" and row["key"] == "je_urbanization_events_1":
            result = journal_objectives.employment_check(world, raw, row)
        if kind == "complete" and row["key"] == "je_boxer_rebellion":
            homeland = journal_crises.homeland_condition(raw)
            if homeland is not None:
                result = Check(homeland, ("日志的汉文化本土完整归属条件" + ("已满足" if homeland else "尚未满足"),))
        if kind == "complete" and row["key"] == "je_warlord_china":
            checks = journal_crises.unity_checks(raw)
            if checks:
                row["unity_conditions"] = checks
                result = Check(all(checks.values()), tuple(f"{k} = {v}" for k, v in checks.items()))
        if kind == "complete" and row.get("petition", {}).get("law"):
            law = row["petition"]["law"]
            current = world.laws.get(gd.laws[law]["group"])
            if current and current.key:
                result = Check(current.key == law, (f"请愿要求 {law}，现行法 {current.key}",))
        met = result.met if result else None
        details = dict(kind=kind, goal=goal, effect=effect, met=met)
        if result:
            details["evidence"] = list(result.facts)
            if result.missing:
                details["missing"] = list(result.missing)
                if met is None or (kind == "complete" and met is False):
                    gap(row, "observation", ", ".join(result.missing[:5]), f"{kind} 结局有未核验条件")
        row["outcomes"].append(details)
        if kind == "complete":
            good.append(details)
            if result:
                targets.update(result.targets)
            for field, _, choice in nodes(path.get("trigger")):
                if field.lower() != "or":
                    continue
                options = law_alternatives(gd, choice)
                enacted = next((law for law in options if law in check.laws), None)
                if enacted:
                    row.setdefault("law_paths", []).append(dict(options=list(options), selected=enacted,
                                                                 status="enacted"))
                    row["reason"] = f"{gd.name('laws', enacted)}已生效，继续核对其余结局条件"
        if kind in ("fail", "timeout") and effect:
            row["failure_cost"].append(effect)
        if kind == "fail" and met is True:
            row["risk"] = "critical"
    row["status"] = text(raw.get("status"), 260)
    row["description"] = text(raw.get("description"), 260)
    timeout = text(raw.get("on_timeout"))
    if timeout:
        row["failure_cost"].append(timeout)
    row["failure_cost"].extend(p["effect"] for p in live if p["timeout"] and p["effect"])
    row["failure_cost"] = list(dict.fromkeys(row["failure_cost"]))
    if not row["failure_cost"] and (not spec or any(p["kind"] in ("fail", "timeout") for p in row["outcomes"])):
        gap(row, "observation", "failure_cost", "未读到失败或超时效果，不将其视为无代价")
    # A localized goal can be a placeholder. Preserve the live status and
    # consequences even when only the static tree can name the conditions.
    live_goal = next((p["conditions"] for p in live if not p["timeout"] and p["conditions"]), "")
    static_goal = next((p["goal"] for p in good if p["goal"] and p["goal"] != "完成条件"), "")
    row["goal"] = text(raw.get("goal"), 280) or static_goal or live_goal or row["status"] or row["description"]
    if not row["goal"]:
        row["goal"] = text(raw.get("progress")) or "核实结局条件"
        gap(row, "observation", "goal", "缺少可解析的达成标准")
    reached = any(p["met"] is True for p in good)
    if reached or len(good) > 1:
        targets.clear()
    if len(good) > 1 and not reached:
        gap(row, "policy", "outcomes", "存在多条成功路径，尚不能比较各条路径的净收益")
    if not good and any(p["kind"] == "other" for p in row["outcomes"]):
        gap(row, "policy", "outcomes", "结局取决于参与方或隐含条件，不能按界面颜色判断收益")
    return targets, reached


def _options(gd, world, raw, spec, library, row):
    scripts = {k: library.get("buttons", {}).get(k, {}) for k in spec.get("scripted_button", ())}
    check = Conditions(gd, world, raw, spec, row["progress"])
    for button in raw.get("buttons") or ():
        if not isinstance(button, Mapping):
            gap(row, "observation", "buttons", "按钮读数无效")
            continue
        name = text(button.get("name"))
        matched = [key for key, item in scripts.items() if name and (
            item.get("name") == name or name in item.get("aliases", ()))]
        key = button.get("key") or (matched[0] if len(matched) == 1 else None)
        static = scripts.get(key, {})
        selected = button.get("selected") is True
        possible = button.get("possible") is True
        reason = "已生效，避免重复" if selected else "目前不可用" if not possible else "需有已核验目标与代价的专用规则"
        conditions = check.evaluate(static["possible"]) if static.get("possible") else None
        impacts = list(dict.fromkeys(BUTTON_RISKS[k] for k, _ in effects(static.get("effect")) if k in BUTTON_RISKS))
        if possible and not selected:
            if button.get("cooldown"):
                reason = "按钮仍在冷却，等待下一次可用性核验"
            elif impacts:
                reason = "可能" + "、".join(impacts[:4]) + "，尚未核实净收益和执行后核验条件"
            else:
                reason = "缺少可验证的按钮效果与执行回执，不能仅凭可点击状态操作"
            if number(button.get("cost")):
                reason += f"，另有未预留开支 {number(button.get('cost')):g}"
        row["options"].append(dict(key=key, name=name, possible=possible, selected=selected,
                                   desc=text(button.get("desc")) or text(static.get("summary")),
                                   effects=impacts, cost_known=button.get("cost") is not None,
                                   prerequisites=list(conditions.facts) if conditions else [],
                                   missing=list(conditions.missing) if conditions else [],
                                   cost=number(button.get("cost")), cooldown=button.get("cooldown") is True,
                                   decision="observe" if selected else "defer", reason=reason))


def _recognition(gd, world, facts, row, targets):
    laws = {v.key for v in world.laws.values()}
    literacy = number(world.country.get("literacy"))
    reasons, penalties = [], {"law_traditionalism", "law_serfdom", "law_outlawed_dissent", "law_isolationism"}
    contact, relations, source = recognition_contact(world)
    ranks = {field: integer(world.country.get(field), 1) for field in RANKINGS}
    embassies = integer(getattr(world, "embassy_count", None))
    factor = next((p for p in row["progress_factors"] if p["bar"] == "earn_recognition_progress_bar"), {})
    subtotal = factor.get("observed_subtotal")
    score = subtotal if not factor.get("missing") else None
    info = row["recognition"] = dict(**ranks, embassy_count=embassies, great_power_relations=relations,
                                     relations_met=contact, relations_source=source,
                                     known_monthly=subtotal, net_monthly=score)
    if subtotal is not None:
        reasons.append(("月度净变化" if score is not None else "已知月度分项合计") + f" {subtotal:+g}")
    if ranks["gdp_ranking"]:
        rank = ranks["gdp_ranking"]
        reasons.append(f"GDP 第 {rank}" + ("（+1）" if rank <= 10 else "（−1）" if rank > 30 else ""))
    if ranks["gdp_per_capita_ranking"] and ranks["gdp_per_capita_ranking"] <= 20:
        reasons.append("人均 GDP 前二十（+1）")
    if ranks["sol_ranking"] and ranks["sol_ranking"] <= 20:
        reasons.append("生活水平前二十（+1）")
    elif facts.distress:
        targets.add(("policy", "sol"))
        targets.add(("policy", "food"))
    if embassies is not None:
        reasons.append(f"收到使馆条款 {embassies} 份")
    for law in sorted(laws & penalties):
        reasons.append(f"{gd.name('laws', law) or law} 每月 −1")
        targets.add(("exit", law))
    if "law_traditionalism" in laws:
        current = number(world.country.get("bureaucracy"))
        goal = facts.reform_cost + float(profile(world).get("institution_bureaucracy_buffer", 500))
        if current is not None and goal > current:
            targets.add(("policy", "bureaucracy"))
            info["bureaucracy_gap"] = ceil(goal - current)
            reasons.append(f"摆脱传统主义尚缺约 {info['bureaucracy_gap']:,} 行政力")
    if "lawgroup_slavery" in world.laws and "law_slavery_banned" not in laws:
        reasons.append("未废奴每月 −1")
        targets.add(("law", "law_slavery_banned"))
    if laws & VOTING:
        reasons.append("选举权每月 +1")
    else:
        targets.add(("policy", "voting"))
    if literacy is None:
        gap(row, "observation", "literacy", "识字率未知")
    elif literacy < .4:
        targets.add(("policy", "literacy"))
        reasons.append(f"识字率 {literacy:.1%}" + (" 每月 −1" if literacy < .2 else "，未到 40% 加分线"))
    else:
        reasons.append(f"识字率 {literacy:.1%} 每月 +1")
    if world.wars or world.threatened:
        targets.add(("policy", "defense"))
    if contact:
        allies = [tag for tag, level in relations.items() if level is not None and level >= 50]
        reasons.append("列强关系已达 50" + (f"（{'、'.join(allies)}）" if allies else ""))
    else:
        targets.add(("policy", "relations"))
        reasons.append("争取与至少一个列强关系达到 50")
        if contact is None:
            gap(row, "observation", "great_power.relations", "未核实和睦关系，不能从改善关系命令推断已达标")
    row.update(goal="认可进度达到 200，且与至少一个列强关系和睦",
               reason="，".join(reasons))


def _food(world, facts, row, targets):
    price = world.prices.get("grain", {})
    p, base = number(price.get("price")), number(price.get("base"))
    ratio = p / base if p and base else None
    famine = [s.name for s in world.states if s.famine]
    if not ratio:
        gap(row, "observation", "prices.grain", "无法核对粮价")
    if not world.states:
        gap(row, "observation", "states.famine", "缺少各州饥荒读数")
    # Climate updates monthly. A one- or two-week apparent overrun from a
    # 28/31-day observation window is not evidence of serious delay.
    lag = row["eta_days"] - row["days_left"] if row["eta_days"] and row["days_left"] else None
    shortage = facts.shortages.get("grain", 0)
    signals = []
    if famine:
        signals.append("饥荒")
    if ratio and ratio >= 1.1:
        signals.append("粮价高出基价至少 10%")
    if shortage >= .12 or facts.grain_at_risk:
        signals.append("供应紧张")
    if lag and lag > 31:
        signals.append("回暖预计延误超过一个月")
    row["food"] = dict(grain_price_ratio=ratio, shortage=shortage, famine=famine, signals=signals,
                       projected_delay_days=lag)
    if signals:
        targets.add(("policy", "food"))
    if signals or facts.distress:
        targets.add(("policy", "sol"))
    if famine:
        row["risk"] = "critical"
    return (("粮价相对基价未知" if not ratio else f"粮价为基价的 {ratio:.0%}")
            + ("，饥荒州 " + "、".join(famine[:4]) if famine else "")
            + ("，" + "、".join(signals) if signals else "，未见需要追加粮食项目的证据"))


def _qing(world, facts, raw, row, targets):
    key = row["key"]
    if key == "je_warlord_china":
        points = facts.unity
        row.update(goal="保住统一度，降至零会触发分裂。完成还需义和团胜利、获得认可和废除君主制",
                   reason=f"统一度 {points if points is not None else '未知'}/5，借款、成为附庸或首次废君主制均有失分风险")
        if checks := row.get("unity_conditions"):
            names = {"boxer_victory": "义和团胜利", "recognized": "获得认可", "abolition": "完成废君主制日志"}
            missing = [names[key] for key, ready in checks.items() if not ready]
            if missing:
                row["reason"] += "。仍未达成" + "、".join(missing)
        if points is None:
            gap(row, "observation", "fragile_unity", "缺少统一度，不能推断改革余量")
        if points is not None and points <= 2:
            row["risk"] = "critical"
        if facts.treasury.emergency:
            targets.add(("policy", "cash"))
        if world.wars or world.threatened:
            targets.add(("policy", "defense"))
        if "je_earn_recognition" in (world.journal_keys or ()) and not recognition_contact(world)[0]:
            targets.add(("policy", "relations"))
    elif key == "je_opium_obsession":
        row["goal"] = "累计 60 个和平禁烟月，维持禁令并避免自由贸易触发失败"
        current = next((p["value"] for p in row["progress"] if p["kind"] == "goal"), None)
        need = ceil(max(0, 60 - current)) if current is not None else None
        reasons = []
        if need is not None:
            reasons.append(f"还需 {need} 个和平禁烟月")
            if row["days_left"] is not None and need and (need - 1) * 28 > row["days_left"]:
                row.update(feasibility="too_late", risk="critical")
                reasons.append("剩余天数不足，优先减轻超时后的财政与统一压力")
        if world.wars:
            targets.update({("policy", "peace"), ("policy", "defense")})
            reasons.append("战时停止累计，只考虑已核实无损失的和约")
        if profile(world).get("opium_war") != "continue_resistance":
            reasons.append("旧局已进入抵抗路线，和平优先，维持现状且不新增禁贸")
            for option in row["options"]:
                option.update(decision="observe", reason="不升级既有冲突，也不擅自解除已有禁令")
        elif not any(o["possible"] and not o["selected"] for o in row["options"]):
            reasons.append("禁令按钮不可用，保持现状并复核进度")
        else:
            reasons.append("仅考虑明确的禁烟操作，不自动解禁")
        row["reason"] = "，".join(reasons)
        row["failure_cost"].append("超时可能增加激进派，脆弱的统一存在时减一点")
    elif key == "je_chinese_missions":
        row.update(goal="驱逐传教士后还需获得认可或满足相应宗教、贸易、边境法律条件",
                   reason="驱逐会占用 200 权威、损害部分国家关系并降低基督徒生活水平。先评估动乱和外交代价")
        for option in row["options"]:
            option.update(decision="decline", reason="驱逐可能造成相关国家关系 −25 和部分人口生活水平 −2")
        authority = number(world.country.get("authority"))
        if authority is not None and authority < 200:
            row["reason"] += f"。当前权威 {authority:g}，未达到 200"
        gap(row, "observation", "missionary_states, affected_countries", "未核实具体传教州与受影响国家，避免盲目驱逐")
        if facts.distress:
            targets.add(("policy", "sol"))
        if "je_earn_recognition" in (world.journal_keys or ()) and not recognition_contact(world)[0]:
            targets.add(("policy", "relations"))
    elif key in QING_CRISIS:
        if world.wars or world.threatened:
            targets.add(("policy", "defense"))
        if facts.distress:
            targets.add(("policy", "sol"))
        if key == "je_heavenly_kingdom_main":
            row.update(goal="防止拜上帝会蔓延并触发内战",
                       reason="四州出现拜上帝会且有州满足低接纳、信徒比例与 15% 动乱等条件时会触发危机")
            gap(row, "observation", "state.god_worshippers, religious_acceptance", "不能从全国激进派推算受影响州数")
        elif key == "je_taiping":
            row.update(reason="太平天国仍存在时与其停战会触发失败，保留防御与动员，拒绝单独白和", risk="critical")
        elif key == "je_boxer_rebellion":
            row["reason"] = "核实汉文化本土归属和时限，不主动开战"
        else:
            row["reason"] = "依据当前阵营的存续和战局优先保障防御，不沿用对方胜利条件"
    if key in ("je_chinese_missions", "je_heavenly_kingdom_main"):
        incorporated = [s for s in world.states if s.incorporated]
        known = [(s, number(getattr(s, "turmoil", None))) for s in incorporated]
        measured = [(s, v) for s, v in known if v is not None and 0 <= v <= 1]
        exposed = sorted(((s, v) for s, v in measured if v >= .15), key=lambda pair: -pair[1])
        row["turmoil"] = dict(measured=len(measured), above_threshold=len(exposed),
                              highest=[dict(state=s.id, name=s.name, rate=v) for s, v in exposed[:5]])
        if len(measured) < len(incorporated) or not measured:
            gap(row, "observation", "state.turmoil", "缺少部分已整合州动乱读数")
        if measured:
            row["reason"] += f"。{len(measured)} 个已读州中 {len(exposed)} 个动乱达到 15%，不能据此断定传教范围"
        for s, _ in exposed[:5]:
            targets.add(("stability", s.id))


def analyze(gd, world, facts, raw, spec, row, library, blocked):
    """Return policy targets backed by this instance's conditions and observations."""
    days, key = row["days_left"], row["key"]
    row.update(risk="critical" if days is not None and days <= 31 else
               "high" if days is not None and days <= 120 else "normal",
               decision="observe", feasibility="undetermined", reason="")
    _options(gd, world, raw, spec, library, row)
    if key in PETITIONS:
        from agent.strategy import petitions
        row["petition"] = petitions.assess(world, raw, blocked)
    targets, reached = _outcomes(gd, world, raw, spec, row, library)
    if key in PETITIONS:
        assessed = row["petition"]
        for button in row["options"]:
            if button["key"] == "je_government_petition_go_away_button" or button["name"] == "撤销请愿":
                button.update(decision="decline", reason="撤销会触发请愿失败，保留继续履约的机会")
            elif button["key"] == "je_government_petition_extension_button" or button["name"] == "申请延期":
                if not assessed.get("extension"):
                    button.update(decision="observe", reason="延期会减少奖励，仅在预计按原期限无法完成且延期后可行时使用")
        row["reason"] = assessed["reason"]
        if assessed.get("expected_days") is not None:
            row["eta_days"] = assessed["expected_days"]
        law = assessed.get("law")
        if law:
            row["goal"] = f"在期限内通过{gd.name('laws', law) or law}"
        else:
            gap(row, "observation", "petition.law", "无法核验请愿要求的法律")
        if assessed.get("status") == "completed":
            reached = True
        elif assessed.get("status") == "enacting":
            row.update(feasibility="in_progress", decision="observe")
        elif law and assessed.get("feasible"):
            targets.add(("law", law))
        else:
            row.update(feasibility="blocked", decision="defer")
    elif key == "je_earn_recognition":
        _recognition(gd, world, facts, row, targets)
    elif key == "je_krakatoa":
        food = _food(world, facts, row, targets)
        row.update(goal="等待气温自然恢复，减少减产造成的饥荒和生活水平损失",
                   reason=f"{food}。温度条由全球变量更新，无法用按钮加速，按粮情安排救济")
    elif key in IMPORTS:
        good = IMPORTS[key]
        policy = ((world.trade_policies or {}).get(good) or {}).get("Import")
        row.update(goal=f"为 {good} 提供进口补贴，价格不高于基价的 120%",
                   reason="以最低档补贴估算持续开支，不能以零关税代替补贴")
        if not policy:
            gap(row, "observation", f"trade_policies.{good}.Import", "缺少现行政策，禁止重复调整")
        elif not policy.startswith("Subventions"):
            targets.add(("import", good))
        else:
            row["reason"] = "进口已获补贴，继续检查价格和期限，避免重复补贴"
    elif key == "je_urbanization_events_2":
        targets.clear()
        journal_urbanization.analyze(gd, world, row, targets)
        urban = row.get("urbanization", {})
        reached = bool(urban and not urban["deficit"] and urban["ten"])
    elif key == "je_urbanization_events_1":
        if not row.get("employment"):
            targets.update(journal_objectives.employment_check(world, raw, row).targets)
        row["goal"] = "自给农人口低于 35%，摆脱农奴制及土地税制，实业家脱离边缘地位"
        row["reason"] = "结合农民占比、改革和工业集团地位推进城市化，避免为达标虚增建筑"
    elif key in ("je_negotiate_sol", "je_negotiate_taxes"):
        targets.add(("policy", "sol"))
        row["reason"] = "在财政护栏内改善生活水平与减税，持续核对承诺期限"
    elif key in SPECIAL:
        _qing(world, facts, raw, row, targets)
    if reached:
        row.update(decision="await_resolution", feasibility="met", reason="已知完成条件已满足，等待游戏结算，不重复执行")
        targets.clear()
    elif (row["eta_days"] is not None and days is not None
          and row["eta_days"] > days + (31 if key == "je_krakatoa" else 0)):
        row.update(risk="high" if row["risk"] == "normal" else row["risk"])
        row["reason"] = (row["reason"] + f" 按最近变化还需约 {row['eta_days']} 天，可能赶不上期限。").strip()
    if not row["reason"]:
        if targets:
            row["reason"] = "优先处理尚未满足的可观测条件，按现有预算和可行性筛选动作"
        elif row["trend"] in ("rising", "falling", "steady"):
            row["reason"] = {"rising": "进度上升，跟踪速度与期限", "falling": "读数回落，检查失败条件与可用干预",
                             "steady": "读数未变化，复核阻碍条件和可用选项"}[row["trend"]]
        elif row["status"] or row["description"]:
            row["reason"] = "已记录实时状态，缺少可核验的推进动作，等待条件变化"
        else:
            row["reason"] = "未确认有利且可执行的路径，保留跟踪并重评"
    if not targets and not reached and not row["gaps"] and not row.get("law_paths") and key not in SPECIAL:
        gap(row, "policy", "action", "没有能安全改变当前条件的策略映射")
    return targets
