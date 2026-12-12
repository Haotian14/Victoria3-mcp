"""事件选项：先过滤财政风险，再优先推进立法，其余按效果关键词打分。"""

from __future__ import annotations

import re
from typing import Any

from agent.observe import Snapshot
from agent.strategy import budget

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
    sign = -1 if any(v in low for v in REDUCE) else 1
    return (good - bad) * sign


def score(event: dict[str, Any], option: dict[str, Any]) -> float:
    text = _clean(option.get("text", "") + " " + option.get("desc", ""))
    total = sum(_clause_score(c) for c in re.split(r"[。；;，,\n]", text) if c.strip())
    if option.get("default"):
        total += 0.1
    return total


def option_cost(option: dict[str, Any]) -> tuple[float, float] | None:
    raw = str(option.get("text", "")) + " " + str(option.get("desc", ""))
    text = _clean(raw).lower()
    cost = 0.0
    for clause in re.split(r"[。；;\n]", raw):
        monetary = any(w in clause.lower() for w in ("money", "£", "金钱", "国库"))
        negative = any(w in clause.lower() for w in ("支付", "花费", "支出", "失去", "减少", "pay", "spend", "lose"))
        negative |= bool(re.search(r"[-−]\s*[\d£]", _clean(clause)))
        if monetary and negative:
            nums = re.findall(r"(?:\d[\d,]*(?:\.\d+)?)[KMB]?", re.sub(r"[\x15\x16][^ !]*!", " ", _clean(clause)), re.I)
            if not nums:
                return None
            amounts = []
            for num in nums:
                mult = {"k": 1e3, "m": 1e6, "b": 1e9}.get(num[-1].lower(), 1)
                amounts.append(float((num[:-1] if mult > 1 else num).replace(",", "")) * mult)
            cost += max(amounts)
    weekly = any(w in text for w in ("每周", "weekly", "per week"))
    return (0.0, cost) if weekly else (cost, 0.0)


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
        if fragile_unity is not None and fragile_unity <= 4 and any(
                w in clause for w in ("发动革命", "支持革命", "加入革命", "start revolution", "play as")):
            return False
    price = option_cost(option)
    return price is not None and (not any(price) or budget.can_spend(snap, upfront=price[0], weekly=price[1]))


def pick(event: dict[str, Any], tag: str = "", snap: Snapshot | None = None,
         fragile_unity: int | None = None) -> int | None:
    """返回要选的选项下标；没有可用选项时返回 None。"""
    opts = [o for o in event.get("options", []) if o.get("enabled")]
    if snap is not None:
        opts = [o for o in opts if fiscal_option_allowed(o, snap, fragile_unity)]
    if not opts:
        return None
    key = (event.get("key") or "").lower()
    if "law" in key or "enact" in key:
        advance = [o for o in opts
                   if any(w in _clean(o.get("text", "") + o.get("desc", "")) for w in LAW_ADVANCE)]
        if advance:
            return max(advance, key=lambda o: score(event, o))["option"]
    best = max(opts, key=lambda o: (score(event, o), o.get("default", False), -o["option"]))
    return best["option"]
