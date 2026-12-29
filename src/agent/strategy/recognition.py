"""Seek an incoming, free embassy article to advance an active recognition journal."""
from __future__ import annotations

from agent.strategy.config import Decision, profile
from agent.strategy.facts import amount
from agent.strategy.journal_tracker import gap


ENTRY = "je_earn_recognition"


def policy(world):
    return profile(world).get("diplomacy", {}).get("recognition_request", {})


def request(world, facts, memory, row):
    """Choose a single partner from currently qualified powers. Never promise a transfer."""
    spec = policy(world)
    if (not spec or not row["active"] or row["key"] != ENTRY or row["ambiguous"]
            or ENTRY not in (world.journal_keys or ())):
        return None
    info = row["recognition"]
    contacts = info["great_power_relations"]
    def wait(reason, missing=""):
        info["request"] = {"status": "defer", "reason": reason}
        row["reason"] += "。使馆条款暂缓，" + reason
        if missing:
            gap(row, "observation", missing, reason)
    bars = [p for p in row["progress"] if p.get("key") == "earn_recognition_progress_bar"]
    if (not row.get("instance_id") or len(bars) != 1 or not amount(bars[0].get("value"))
            or bars[0].get("target") != 200):
        return wait("需核对认可日志实例和进度条", "recognition.progress")
    if world.country.get("rank") not in (1, 3, 5):
        return wait("未核实本国为未受认可国家")
    count = info.get("embassy_count")
    monthly = info.get("net_monthly")
    if bars[0]["value"] >= 200 or (amount(monthly) and monthly > 0
                                  and 200 - bars[0]["value"] <= monthly * spec["review_months"]):
        return wait("按当前进度即将达标")
    records = world.embassy_requests
    if count is None or records is None or count != sum(r.get("status") == "active" for r in records):
        return wait("使馆生效数或条约明细不一致", "embassy_requests")
    if count >= spec["max_active"]:
        return wait("已有足够的生效使馆条款")
    if any(not r.get("partner") or r.get("status") != "active"
           or r.get("target") != world.country["tag"] for r in records):
        return wait("已有待定、冻结或方向未核实的使馆条约")
    if world.proposals or any(r.get("status") == "pending" for r in world.commitments):
        return wait("先核实已有提案")
    if world.wars is None or world.plays is None or world.wars or world.threatened or facts.treasury.emergency:
        return wait("战况或国库不适合新条约")
    if memory.blocked.get("recognition:request", 0) > facts.month:
        return wait("尚在请求间隔内")
    covered = {r["partner"] for r in records}
    partners = [tag for tag, level in contacts.items()
                if tag != world.country["tag"] and tag not in covered and world.partner_ranks.get(tag) == 7
                and amount(level) and level >= spec["minimum_relations"] and level > -20
                and memory.blocked.get("embassy:" + tag, 0) <= facts.month]
    if not partners:
        return wait("暂无关系达标、未覆盖且冷却结束的列强")
    partner = min(partners, key=lambda k: (memory.failures.get("embassy:" + k, 0), -contacts[k], k))
    reason = f"请求 {partner} 提供使馆条款，关系 {contacts[partner]:.0f}，仅接受零转账、无附加义务的协议"
    info["request"] = dict(status="candidate", partner=partner, reason=reason)
    row["reason"] += "。" + reason
    return Decision("request_embassy", dict(partner=partner, days=spec["binding_days"],
                                            instance=row["instance_id"]), reason)
