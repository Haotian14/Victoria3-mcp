"""事件选项：先过滤财政风险，再优先推进立法，其余按效果关键词打分。"""

from __future__ import annotations

import re
from typing import Any

from agent.observe import Snapshot
from agent.strategy import budget, institutions, qing
from agent.strategy.config import profile, profile_for_tag
from agent.strategy.facts import Treasury, amount

GOOD = {
    "创新": 4, "研究": 4, "科技": 3, "识字": 4, "教育": 3, "大学": 2,
    "生活水平": 3, "合法性": 3, "忠诚": 2, "稳定": 2, "秩序": 2,
    "基础设施": 2, "建造力": 3, "建造部门": 2, "投资": 2,
    "工业化": 3, "现代化": 3, "征税能力": 3, "税收": 2, "收入": 1,
    "贸易": 1, "承认": 4, "威望": 1, "人口": 1, "生产率": 2,
    "吞吐": 2, "产值": 2, "市场": 1, "关系": 1, "防御同盟": 3, "同盟": 2,
    "条约": 1, "殖民地": 1, "公司": 1, "创新率": 4,
    "innovation": 4, "research": 4, "literacy": 4, "education": 3,
    "standard of living": 3, "legitimacy": 3, "loyalist": 2, "infrastructure": 2,
    "construction": 3, "investment": 2, "industrialization": 3, "tax capacity": 3,
}
BAD = {
    "战争": 5, "开战": 6, "宣战": 6, "敌对": 2, "冲突": 2,
    "叛乱": 4, "革命": 4, "激进": 3, "动乱": 3, "骚乱": 3,
    "债务": 3, "借债": 3, "破产": 6, "赔款": 3, "割让": 4,
    "屈服": 2, "投降": 5, "禁止": 1, "关闭": 1, "拒绝": 1,
    "刑罚": 2, "处决": 3, "流放": 2, "恶名": 2, "腐败": 2, "歧视": 2,
    "war": 5, "radical": 3, "debt": 3, "bankrupt": 6, "reparations": 3,
}
REDUCE = ("减少", "降低", "失去", "削减", "下降", "恶化", "decrease", "reduce", "lose")
INCREASE = ("增加", "提高", "提升", "获得", "增长", "上升", "改善", "加强", "increase", "gain", "improve")
LAW_ADVANCE = ("推进", "通过", "成功", "支持", "advance", "pass", "success")

_TAG = re.compile(r"#\w+|@\w+!|§[A-Za-z0-9]|\$[^$]*\$")


def _clean(text: str) -> str:
    return _TAG.sub(" ", text or "").replace("\\n", " ").replace("#n", " ")


def _clause_score(clause: str) -> float:
    low = clause.lower()
    good = sum(w for k, w in GOOD.items() if k in low)
    bad = sum(w for k, w in BAD.items() if k in low)
    if any(term in low for term in ("立法成功", "成功率", "enactment success", "enactment chance")):
        good += 12
    if any(term in low for term in ("立法受挫", "立法受阻", "setback", "stall chance")):
        bad += 10
    sign = -1 if (any(v in low for v in REDUCE) or re.search(r"[-−]\s*\d", low)) else 1
    return (good - bad) * sign


def score(event: dict[str, Any], option: dict[str, Any]) -> float:
    text = _clean(option.get("text")) + "；" + _clean(option.get("desc"))
    total = sum(_clause_score(c) for c in re.split(r"[。；;，,\n]", text) if c.strip())
    if option.get("default"):
        total += 0.1
    return total


def option_cost(option: dict[str, Any]) -> tuple[float, float] | None:
    raw = str(option.get("text", "")) + " " + str(option.get("desc", ""))
    cash = weekly = 0.0
    for clause in re.split(r"[。；;\n]", raw.replace("\\n", "\n")):
        monetary = any(w in clause.lower() for w in ("money", "£", "金钱", "国库"))
        negative = any(w in clause.lower() for w in ("支付", "花费", "支出", "失去", "减少", "pay", "spend", "lose"))
        negative |= bool(re.search(r"[-−]\s*[\d£]", _clean(clause)))
        if monetary and negative:
            nums = re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*([KMB](?![a-z])|[千万亿])?",
                              re.sub(r"[\x15\x16][^ !]*!", " ", _clean(clause)), re.I)
            if not nums:
                return None
            amounts = []
            for num, unit in nums:
                mult = {"k": 1e3, "m": 1e6, "b": 1e9, "千": 1e3, "万": 1e4, "亿": 1e8}.get(unit.lower(), 1)
                amounts.append(float(num.replace(",", "")) * mult)
            if any(w in clause.lower() for w in ("每周", "weekly", "per week")):
                weekly += max(amounts)
            else:
                cash += max(amounts)
    return cash, weekly


def fiscal_option_allowed(option: dict[str, Any], snap: Snapshot,
                          fragile_unity: int | None = None) -> bool:
    raw = str(option.get("text", "")) + " " + str(option.get("desc", ""))
    text = _clean(raw).lower()
    for clause in re.split(r"[。；;\n]", text):
        debt = any(w in clause for w in ("借款", "借债", "贷款", "take loan"))
        reducing_debt = re.search(
            r"(?:偿还|归还|减少|降低|清偿|拒绝|避免|停止|repay|reduce).{0,8}(?:贷款|债务|借款|借债|loan|debt)",
            clause,
        )
        if debt and not reducing_debt:
            return False
        if any(w in clause for w in ("宣告破产", "债务违约", "declare bankruptcy")):
            return False
        if any(w in clause for w in ("play as ", "切换至扮演", "转而扮演", "改为扮演",
                                     "将玩家控制的国家从", "actively controlled country from")):
            return False
        if fragile_unity is not None and fragile_unity <= 4 and any(
                w in clause for w in ("发动革命", "支持革命", "加入革命", "start revolution")):
            return False
    price = option_cost(option)
    return price is not None and (not any(price) or budget.can_spend(snap, upfront=price[0], weekly=price[1]))


def _eligible(event, snap, fragile_unity):
    return [o for o in event.get("options", ()) if o.get("enabled")
            and (snap is None or fiscal_option_allowed(o, snap, fragile_unity))]


def accident_response(key, choices, snap):
    """The 1.15.3 accident scripts often apply the same fraction to very different groups."""
    if not key.startswith("industrial_accident_events.") or not snap:
        return None
    # Match localized labels, not option offsets or the default. No execution
    # until the regular fiscal guard and the enabled filter have passed.
    responses = {
        "1": (("必须为这些死者负责", "held responsible for these deaths"), "避免增加下层激进派，追究厂主责任"),
        "2": (("绝不能白白", "not have dyed in vain"), "染厂减产相同，避免额外激化劳工"),
        "4": (("关闭酿酒厂", "close the distilleries"), "接受当地暂时减产，避免四类从业者激进化"),
        "5": (("不应该剥削工人", "workers should not be exploited"), "保护工人，承担上层激进化风险"),
        "6": (("对劳苦大众", "abuse of the common man"), "保护矿工，承担上层激进化风险"),
    }
    variant = key.rsplit(".", 1)[1]
    if variant not in responses:
        return None
    phrases, why = responses[variant]
    if variant == "4" and any(s.famine for s in snap.states):
        # The modifier affects the food industry as a whole, not just liquor.
        phrases = ("不能让一起悲剧", "one tragedy must not stop")
        why = "已有饥荒，避免食品厂吞吐量再减半，承担部分从业者激进化风险"
    matches = [o for o in choices if any(p in _clean(o.get("text")).lower() for p in phrases)]
    if len(matches) == 1:
        return matches[0]["option"], why
    return None


BOXER_EVENTS = frozenset(f"boxer_rebellion_events.{n}" for n in (1, 2, 3))
WAGES = ("工资补贴", "wage subsidies", "law_wage_subsidies", "养老金", "old age pension")
WORKPLACE = ("监管机构", "regulatory bodies", "law_regulatory_bodies")


def _communism_response(world, choices):
    """communism.1 activates a law immediately, even though the event quotes no cash cost."""
    refuse = qing.visible_choice(choices, ("我们决不投降！", "We will not capitulate!"),
                                 (*WAGES, *WORKPLACE, "禁止蓄奴", "slavery banned", "activate_law"))
    abolish = qing.visible_choice(choices, ("最后的奴隶要摆脱苦难。", "Put the last slavers out of their misery."),
                                  (*WAGES, *WORKPLACE))
    regulate = qing.visible_choice(choices, ("保障工人更好的条件。", "Guarantee better conditions for workers."),
                                   (*WAGES, "禁止蓄奴", "slavery banned"))
    c, laws = getattr(world, "country", {}), getattr(world, "laws", {})
    slavery = getattr(laws.get("lawgroup_slavery"), "key", None)
    labor = getattr(laws.get("lawgroup_labor_rights"), "key", None)
    # No bridge estimate exists for the welfare recipients and recurring wage
    # transfers under this shortcut. Treasury reserves are not an expense quote.
    reasons = ["无法核实工资补贴的持续转移支付，不直接启用"]
    if (getattr(world, "wars", None) != () or getattr(world, "threatened", False)
            or c.get("conflict") or c.get("law_enactment")):
        reasons.append("冲突、在途法案或局面不明，不绕过立法流程")
    elif abolish is not None and slavery in {"law_colonial_slavery", "law_debt_slavery", "law_slave_trade",
                                           "law_legacy_slavery"}:
        return abolish, "现行法仍允许蓄奴，选择解放奴隶，不新增社会保障或劳动监管机构"
    elif regulate is not None and labor == "law_no_workers_rights":
        cost = institutions.level_cost(world)
        pending = (institutions.pending_bureaucracy(world)
                   if getattr(world, "institution_details", None) is not None else None)
        reserve = profile(world).get("institution_bureaucracy_buffer", 500)
        balance = c.get("bureaucracy")
        if (not all(amount(v) for v in (cost, pending, balance))
                or (c.get("institutions") and not getattr(world, "institution_details", None))):
            reasons.append("劳动监管机构的行政成本或在途投入无法核实")
        elif balance < cost + pending + reserve:
            reasons.append(f"行政余量 {balance:,.0f}，监管机构及在途投入含缓冲需 {cost + pending + reserve:,.0f}")
        elif (Treasury.read(c).emergency or (c.get("balance") or 0) <= 0
              or (c.get("legitimacy") or 0) < 50):
            reasons.append("财政或合法性不足以承担新增机构")
        else:
            return regulate, (f"改善工作条件，一级监管机构预计占用 {cost:,.0f} 行政力，"
                              f"计入在途投入后仍余 {balance - cost - pending:,.0f}，避免工资补贴的长期转移支付")
    if refuse is None:
        return None, "，".join([*reasons, "没有可核实的无新增负担选项"])
    return refuse, "，".join([*reasons, "拒绝让步，上层人口效忠派增加，部分意识形态的利益集团吸引力可能增加 33%，持续五年"])


def _scripted_response(key, choices, snap, unity):
    if key in BOXER_EVENTS:
        return qing.boxer_reply(snap, key, choices, unity)
    if key == "communism.1":
        return _communism_response(snap, choices)
    return None


def event_reason(world, event, idx, *, blocked=None):
    """Include the feasibility check in the receipt for a new petition."""
    title = event.get("title") or event.get("key", "")
    key = (event.get("key") or "").lower()
    if key in BOXER_EVENTS or key == "communism.1":
        unity = world.country.get("fragile_unity")
        selected, reason = _scripted_response(key, _eligible(event, world, unity), world, unity)
        return f"{title}，{reason}" if selected == idx else title
    if event.get("key") == "opium_wars.1" and world.country.get("tag") == "CHI":
        return qing.opium_reason(world, idx)
    if (event.get("key") or "").lower().startswith("industrial_accident_events."):
        options = _eligible(event, world, world.country.get("fragile_unity"))
        response = accident_response(event["key"].lower(), options, world)
        if response and response[0] == idx:
            return f"{title}，{response[1]}"
    if event.get("key") != "government_petition_events.1":
        return title
    from agent.strategy import petitions
    options = _eligible(event, world, world.country.get("fragile_unity"))
    plan = petitions.event_plan(world, event, options, blocked=blocked)
    if plan["option"] != idx:
        return title
    target = f"承诺 {plan['law']}" if plan["law"] else "拒绝请愿" if idx is not None else "暂无可选方案"
    reasons = [f"{o['law'] or '法律未知'} {o['reason']}" for o in plan["offers"]]
    if not reasons:
        reasons.append(plan["reason"])
    return "，".join([title, target, *reasons])


def pick(event: dict[str, Any], tag: str = "", snap: Snapshot | None = None,
         fragile_unity: int | None = None, *, blocked=None) -> int | None:
    """返回要选的选项下标；没有可用选项时返回 None。"""
    opts = _eligible(event, snap, fragile_unity)
    if not opts:
        return None
    key = (event.get("key") or "").lower()
    scripted = _scripted_response(key, opts, snap, fragile_unity)
    if scripted is not None:
        # No fallback to the game's default if a costly/irreversible choice
        # cannot be validated from the visible event.
        return scripted[0]
    # Match the actual visible option, as the order changes with eligibility.
    country = profile_for_tag(tag)
    rule = country.get("event_choices", {}).get(key, {})
    want = rule.get("match", ())
    if key == "government_petition_events.1":
        from agent.strategy import petitions
        return petitions.choose(snap, event, opts, blocked=blocked)
    if key == "opium_wars.1" and (tag == "CHI" or getattr(snap, "country", {}).get("tag") == "CHI"):
        return qing.opium_reply(snap, opts, fragile_unity)
    if not rule and (response := accident_response(key, opts, snap)):
        return response[0]
    elif key == "labor_rights.3":
        # Individual redemption removes two living-standard points from
        # subsistence farmers for up to 600 months. No compensation trades
        # ten points of enactment chance for one phase if still available.
        progress = (snap.country.get("law_enactment") if snap else None) or {}
        strong = (progress.get("success") or 0) >= .35 and (progress.get("setbacks") or 0) < 2
        free = ("你不能拥有一个人", "you cannot own a human being")
        public = ("国家会出这笔钱", "the state will make up the cost")
        for phrases in ((free, public) if strong else (public, free)):
            for option in opts:
                if any(p in _clean(option.get("text", "")).lower() for p in phrases):
                    return option["option"]
    elif key == "dt_society_events.3":
        if "empiricism" not in getattr(snap, "researched", ()):
            want = ("现代制度应当采用现代方法", "modern institutions should employ modern methods")
        elif "medical_degrees" not in getattr(snap, "researched", ()):
            want = ("使医疗职业正规化", "formalize the medical profession")
    elif key == "generic_laws.3":
        want = ("打破僵局", "break the bill from deadlock")
    elif key == "generic_laws.5" and snap:
        # Cutting red tape protects enactment odds but takes five percent
        # of national bureaucracy. Do not turn a thin surplus into tax waste.
        c = snap.country
        margin = (c.get("bureaucracy") or 0) - (c.get("bureaucracy_income") or 0) * .05
        if margin < 0 or not c.get("bureaucracy_income"):
            want = ("盘根错节的法律体系", "labyrinthine legal system")
        else:
            want = ("摈弃一些繁文缛节", "cut through at least some")
    elif key == "generic_laws.6":
        want = ("只需要", "assent is all that is required")
    elif key in ("generic_laws.8", "generic_laws.11"):
        progress = (snap.country.get("law_enactment") if snap else None) or {}
        setbacks, success = progress.get("setbacks"), progress.get("success")
        if amount(setbacks) and setbacks < 2 and amount(success) and success < .45:
            want = ("公开重写", "新草案的监督权", "make a show of a rewrite", "custodianship over a new draft")
        elif key == "generic_laws.8":
            # At the setback limit the rewrite is hidden. Protect the bill
            # (-10 points) instead of accepting the default -15 points.
            want = ("必须为这次挫折负责", "take the blame for this setback")
    elif key == "ig_leaders.20":
        want = ("荒诞至极",)
    for phrase in want:
        for option in opts:
            if phrase.lower() in _clean(option.get("text")).lower():
                return option["option"]
    if rule.get("require"):
        return None
    if "law" in key or "enact" in key:
        advance = [o for o in opts if score(event, o) >= 0
                   and any(w in (_clean(o.get("text")) + _clean(o.get("desc"))).lower() for w in LAW_ADVANCE)]
        if advance:
            return max(advance, key=lambda o: score(event, o))["option"]
    best = max(opts, key=lambda o: (score(event, o), o.get("default", False), -o["option"]))
    return best["option"]
