"""研究：按 data/strategy.json 的 tech_priority 依次推进，缺前置时先研究前置。

返回按优先级排好的候选（多个），由协调器分配单个研究槽并核对冷却 ——
可研究与否（是否已在研究、前置是否满足、是否已完成）以游戏的 IsValid 为准，这里只排顺序。
"""

from __future__ import annotations

from agent.gamedata import GameData
from agent.strategy.config import Decision, cfg


def _path(gd: GameData, target: str, done: set[str], blocked: set[str] | None = None) -> list[str]:
    """目标科技还缺的前置，按先后（前置在前）。"""
    order: list[str] = []
    seen: set[str] = set()
    visiting: set[str] = set()
    forbidden = blocked or set()

    def visit(t: str) -> bool:
        if t in done or t in seen:
            return True
        if t in forbidden or t not in gd.techs or t in visiting or not gd.techs[t].get("can_research", True):
            return False
        visiting.add(t)
        for r in gd.techs[t].get("requires", []):
            if not visit(r):
                return False
        visiting.remove(t)
        seen.add(t)
        order.append(t)
        return True

    return order if visit(target) else []


def candidates(gd: GameData, researched: set[str], researching: str | None,
               priority: list[str] | None = None, blacklist: set[str] | None = None) -> list[Decision]:
    if researching:
        return []
    out: list[Decision] = []
    seen: set[str] = set()
    blocked = set(blacklist or ())
    for target in (priority or cfg()["tech_priority"]):
        if target in blocked:
            continue
        for t in _path(gd, target, researched, blocked):
            if t not in seen:
                seen.add(t)
                why = "优先科技" if t == target else f"{target} 的前置"
                out.append(Decision("research", {"tech": t}, why))
    # 优先表走完后：时代最早的生产科技优先，研究槽别空着；黑名单（时代 5 陷阱等）不补位
    rest = sorted((k for k, v in gd.techs.items()
                   if k not in researched and k not in seen and k not in blocked and v.get("can_research", True)
                   and _path(gd, k, researched, blocked)),
                  key=lambda k: (gd.techs[k]["era"], gd.techs[k]["category"] != "production", k))
    out += [Decision("research", {"tech": t}, "优先表外，按时代补位") for t in rest[:20]]
    return out
