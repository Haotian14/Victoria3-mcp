"""外交提议按条款及受益方核验，避免因标题、国名或邀请方向引入额外义务。"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from agent.strategy.config import profile
from agent.strategy.facts import amount

# 1.13 简中实际名称：defensive_pact=共同防御条约、guarantee=保证独立、offer_embassy=建立大使馆、
# trade_privilege=贸易特权；旧关键词匹配不上会把它们静默拒绝（承认路线靠使馆 +1/月）。
DEFAULT_GOOD = ("共同防御条约", "防御同盟", "同盟", "保证独立", "保障独立", "保独", "建立大使馆", "使馆",
                "贸易特权", "贸易协定", "改善关系", "和平", "停战", "白和")
PROTECTIVE = ("共同防御条约", "防御同盟", "同盟", "保证独立", "保障独立", "保独")
DEFAULT_BAD = ("要求", "最后通牒", "割让", "赔款", "宣战", "战争", "屈服", "投降",
               "义务", "投资权", "治外法权", "条约港")


def accept_proposal(proposal: dict[str, Any], snap: Any = None) -> bool:
    """Unknown terms, demands and sways never authorize an agreement."""
    if proposal.get("kind") not in ("action", "treaty"):
        return False
    if proposal["kind"] == "treaty":
        tag = (getattr(snap, "country", {}) or {}).get("tag")
        terms = proposal.get("articles")
        if (not tag or not isinstance(terms, (list, tuple)) or not terms
                or not all(isinstance(t, Mapping) for t in terms)):
            return False
        incoming = {"offer_embassy", "guarantee_independence", "money_transfer"}
        partner = terms[0].get("source")
        return bool(partner and partner != tag and all(
            t.get("source") == partner and t.get("target") == tag and t.get("kind") in incoming
            for t in terms))
    spec = profile(snap).get("diplomacy") or {}
    bad = tuple(spec.get("reject_keywords") or DEFAULT_BAD)
    good = tuple(spec.get("accept_keywords") or DEFAULT_GOOD)
    text = proposal.get("name") or ""
    if any(x in text for x in bad):
        return False
    if any(x in text for x in PROTECTIVE):
        # 1.15 alliances and defensive pacts are reciprocal. The invitation
        # direction cannot establish the direction of individual obligations.
        return False
    return any(x in text for x in good)


def frontier_partners(snap):
    own = getattr(snap, "country", {}).get("tag")
    return tuple(tag for tag in profile(snap).get("defense", {}).get("frontier_partners", ())
                 if isinstance(tag, str) and re.fullmatch("[A-Z0-9]{3}", tag) and tag != own)


def frontier_priority(world, tag, act):
    """None vetoes this action. Zero preserves the ordinary diplomatic rotation."""
    if tag not in frontier_partners(world):
        return 0
    spec = profile(world)["defense"]
    subject = tag in spec.get("frontier_subjects", ())
    if subject and act.get("our_subject") is not True:
        return None
    if (any(p.get("targeted") and p.get("initiator_tag") == tag for p in world.plays or ())
            or any(w.get("targeted") and any(row.get("tag") == tag for row in w.get("attackers", ()))
                   for w in world.wars or ())):
        return None
    rank, relation = world.partner_ranks.get(tag), world.partner_relations.get(tag)
    influence = world.country.get("influence")
    # 1.15.3 improve relations costs 150 before rank scaling. Budget the
    # great-power rate even for smaller partners and only start one pact.
    if ((amount(relation) and relation >= 50)
            or (amount(influence) and influence < 300 + spec["frontier_influence_reserve"])):
        return None
    if not (amount(rank) and 1 <= rank <= 7 and amount(relation) and amount(influence)):
        return None if subject else 0
    return 8 if relation < spec["frontier_threat_relations"] else 3


def improve_targets(snap: Any = None) -> list[str]:
    spec = profile(snap).get("diplomacy") or {}
    base = spec.get("improve_relations") or ["RUS", "FRA", "PRU"]
    return list(dict.fromkeys([*base, *frontier_partners(snap)]))


def declined_sway(request, proposals, plays):
    """The icon may persist until the next day after both commands are disabled."""
    if request.get("kind") != "sway" or request.get("accept") is not False:
        return False
    matching = [p for p in proposals if all(p.get(k) == request[k] for k in ("name", "actor", "kind"))]
    if matching and (len(matching) != 1 or matching[0].get("can_accept") is not False
                     or matching[0].get("can_decline") is not False):
        return False
    relevant = [p for p in plays if request["actor"] in (p.get("initiator"), p.get("target"))]
    return len(relevant) == 1 and all(relevant[0].get(k) is False
                                      for k in ("committed", "supports_initiator", "supports_target"))


def match_action(act: dict[str, Any], keywords: Any) -> bool:
    """外交行动匹配：action key 或中文名包含任一关键词。"""
    text = f"{act.get('action', '')} {act.get('name', '')}".lower()
    return any(str(k).lower() in text for k in (keywords or ()))
