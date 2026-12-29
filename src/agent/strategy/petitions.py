"""Law petitions, using only the current journal, event and law observations.

The promise is stored by the game. A reload, lost event receipt or another
controller must not cause the requested law to be forgotten or enacted twice.
"""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from math import ceil
from unicodedata import normalize

from agent import gamedata
from agent.bridge import plain
from agent.strategy import institutions, politics, trade_reform
from agent.strategy.config import Decision, profile
from agent.strategy.facts import EXIT_TRADITIONALISM, NO_INSTITUTION, Treasury, amount, fragile_points, traditionalism_cost
from agent.strategy.intents import intent
from agent.strategy.journal_tracker import calendar, deadline, identity


EVENT = "government_petition_events.1"
PETITION = "je_government_petition"
ENTRIES = frozenset((PETITION, "je_government_petition_negotiation_version",
                     "je_government_petition_negotiation_version_b"))
# 1.15.3 common/journal_entries/00_ig_agendas.txt and common/law_groups/00_laws.txt
TERM = 1825
EXTENSION = 1095
CHECKPOINT_DAYS = {"lawgroup_governance_principles": 200, "lawgroup_distribution_of_power": 150,
                   "lawgroup_economic_system": 150, "lawgroup_slavery": 150}


def _text(value):
    text = normalize("NFKC", plain(str(value or ""))).replace("\x16", "").casefold()
    return " ".join(text.replace("’", "'").replace("‐", "-").split())


@lru_cache(maxsize=1)
def _aliases():
    names = {}
    for key, row in gamedata.get().laws.items():
        for alias in (key, *row.get("name", {}).values()):
            if alias:
                names[_text(alias)] = key
    # Match "No Migration Controls" before "Migration Controls", etc.
    patterns = []
    for name in sorted(names, key=len, reverse=True):
        escaped = re.escape(name)
        if name.isascii():
            escaped = r"(?<![a-z0-9_])" + escaped + r"(?![a-z0-9_])"
        patterns.append(escaped)
    return names, re.compile("|".join(patterns))


def identify(*sources):
    """Use the most specific unambiguous observation. Never guess between laws."""
    names, pattern = _aliases()
    for source in sources:
        if not source or str(source).startswith("\x01"):
            continue
        matches = {names[m.group()] for m in pattern.finditer(_text(source))}
        if len(matches) == 1:
            return matches.pop()
    return None


def _entry_law(entry):
    conditions = "；".join(str(o.get("conditions") or "") for o in entry.get("outcomes") or ()
                          if not o.get("timeout"))
    return identify(entry.get("status"), entry.get("description"), entry.get("goal"), conditions)


def _sponsor(world, text):
    # The actual event title and journal status both begin with the IG name.
    # Do not infer a sponsor from the law's supporters or cached IG positions.
    label = _text(text).removeprefix("the ")
    matches = [ig for ig in getattr(world, "igs", ()) if ig.name and label.startswith(_text(ig.name))]
    return matches[0] if len(matches) == 1 else None


def _offer(event, option):
    """Each option may name a different law. A compromise never inherits the original."""
    text, desc = _text(option.get("text")), _text(option.get("desc"))
    if ("目前的形势不允许" in text or "present situation does not allow" in text
            or "请愿会被拒绝" in desc.replace(" ", "") or "petition will be rejected" in desc):
        return "decline", None
    if "作为折中" in text or "as a compromise" in text:
        effect, title = identify(desc), identify(text)
        return "compromise", None if effect and title and effect != title else effect or title
    if (option.get("default") or "看看我们能做什么" in text or "see what we can do" in text
            or "未来五年内通过" in desc or "within the next five years" in desc):
        return "accept", identify(desc, text, event.get("description"))
    return "unknown", None


def targets(journal, events):
    """Additional observations for the adapter. This does not authorize a bill."""
    laws = []
    for entry in journal.get("journal_entries", ()):
        if entry.get("key") in ENTRIES and entry.get("active") is not False:
            laws.append(_entry_law(entry))
    for event in events:
        if event.get("key") == EVENT:
            laws.extend(_offer(event, option)[1] for option in event.get("options", ()) if option.get("enabled"))
    return [(gamedata.get().laws[key]["group"], key) for key in dict.fromkeys(laws) if key]


def _estimate(group, legitimacy, success, advance, *, progress=None, bonus=True):
    """Scheduling estimate only. A favourable event need not advance a stage."""
    progress = progress or {}
    phase = progress.get("phase_number")
    if not amount(phase):
        match = re.fullmatch(r"enactment_phase_([012])", str(progress.get("phase") or ""))
        phase = int(match[1]) if match else 0
    speed = 1 + .25 * bonus + (.25 if legitimacy >= 90 else -.25 if legitimacy < 50 else 0)
    interval = progress.get("total_days")
    if not amount(interval) or interval <= 0:
        interval = CHECKPOINT_DAYS.get(group, 100) / speed
    remaining = progress.get("remaining_days")
    if not amount(remaining) or remaining < 0:
        fraction = progress.get("progress")
        remaining = interval * (1 - fraction) if amount(fraction) and 0 <= fraction <= 1 else interval
    rate = max(.05, min(1, (success or 0) + .5 * (advance or 0)))
    checkpoints = max(1, politics.PHASES - phase) / rate
    return ceil(remaining + interval * (checkpoints - 1))


def _current_days(progress, legitimacy, bonus):
    group = gamedata.get().laws.get(progress.get("law"), {}).get("group")
    return _estimate(group, legitimacy, progress.get("success"), progress.get("advance"),
                     progress=progress, bonus=bonus)


def _busy_only(reason):
    clauses = [s for s in _text(reason).split(";") if s.strip()]
    return bool(clauses) and all("已经在制定" in s or "already enacting" in s for s in clauses)


def _checkpoint(assessment, success, advance, stall, debate):
    """Advancement events may leave the proposal at the same stage."""
    odds = dict(success=success, advance=advance, stall=stall, debate=debate)
    assessment["checkpoint"] = {k: v for k, v in odds.items() if amount(v) and 0 <= v <= 1}
    text = politics.checkpoint_summary(success, advance)
    if "stall" in assessment["checkpoint"]:
        text += f"、停滞 {stall:.1%}"
    return text


def _promise_block(world, law, progress):
    """A second bill must fit *after* the bill now moving through parliament."""
    c = world.country
    active = {row.key for row in world.laws.values()}
    if any(row["law"] != law and row["law"] not in active for row in getattr(world, "commitments", ())):
        return "现有条约义务影响履约期限"
    for entry in getattr(world, "journal", {}).get("journal_entries", ()):
        if entry.get("key") in ENTRIES and entry.get("active") is not False:
            if entry.get("partial") or _entry_law(entry) not in active | {law}:
                return "已有其他请愿尚未兑现"
    required = 0.
    for key in {law, progress.get("law")} - {None}:
        group = gamedata.get().laws.get(key, {}).get("group")
        current = world.laws.get(group)
        if not current or not current.key:
            return "现行法律或在途立法成本不可读"
        if current.key in NO_INSTITUTION and current.key != key:
            cost = institutions.level_cost(world)
            if not cost:
                return "新增机构官僚成本不可读"
            required += cost
        if key in EXIT_TRADITIONALISM and current.key == "law_traditionalism":
            if not all(amount(c.get(k)) for k in ("bureaucracy_income", "bureaucracy", "institutions")):
                return "经济改革官僚成本不可读"
            required += traditionalism_cost(world)
    if required:
        pending = institutions.pending_bureaucracy(world) if world.institution_details else 0
        if (pending is None or not amount(c.get("bureaucracy"))
                or (c.get("institutions") and not world.institution_details)):
            return "可用官僚或在途机构成本不可读"
        required += pending + profile(world).get("institution_bureaucracy_buffer", 500)
        if c["bureaucracy"] < required:
            return f"含在途义务需官僚余量 {required:,.0f}，当前 {c['bureaucracy']:,.0f}"
        if not amount(c.get("balance")) or c["balance"] <= 0:
            return "无周结余承担额外行政负担"
    return ""


def _assess(world, law, days, *, new=False, bonus=True, blocked=None):
    data = dict(law=law, days_left=days, status="unknown", feasible=False, policy_score=None,
                expected_days=None, extension=None)

    def result(reason, recommendation="重新核对请愿", status="unknown", feasible=False):
        return dict(data, reason=reason, recommendation=recommendation, status=status, feasible=feasible)

    if not law:
        return result("无法唯一识别请愿法律")
    if world is None:
        return result("没有当前局面")
    group = gamedata.get().laws[law]["group"]
    current = world.laws.get(group)
    if not current or not current.key:
        return result("现行法律不可读")
    if current.key == law:
        return result("该法已生效", "等待日志结算", "completed", True)
    c = world.country
    progress = c.get("law_enactment") or {}
    legitimacy = c.get("legitimacy") or 0
    if progress and (not progress.get("law") or any(
            not amount(progress.get(k)) or not 0 <= progress[k] <= 1 for k in ("success", "advance"))):
        return result("正在立法的目标或概率不可读")
    unity = fragile_points(getattr(world, "journal", {}), c)
    safe = politics.guard_fragile_unity([(group, law)], unity)
    if new:
        reasons = [_promise_block(world, law, progress)]
        if not safe:
            reasons.append("可能耗尽脆弱的统一")
        if getattr(world, "wars", ()) or getattr(world, "threatened", False) or c.get("conflict"):
            reasons.append("本国处于冲突中")
        if legitimacy < 25 or Treasury.read(c).emergency:
            reasons.append("合法性或财政储备不足")
        if any(reasons):
            return result("，".join(filter(None, reasons)), "避免新增承诺", "infeasible")
    if progress.get("law") == law:
        data["expected_days"] = _current_days(progress, legitimacy, bonus)
        observed = _checkpoint(data, progress["success"], progress["advance"],
                               progress.get("stall"), progress.get("debate"))
        if new and (progress["success"] <= 0 or progress["success"] + progress["advance"] < .10
                    or (progress.get("stall") or 0) >= .70 or politics.should_stop(progress)
                    or data["expected_days"] + 31 > TERM):
            return result("正在立法但无法预期按期通过", "避免新增承诺", "infeasible")
        return result(f"请愿法案正在立法，{observed}", "跟踪检查点与受挫次数", "enacting", True)
    if law not in politics.policy_laws(world):
        return result("法律不在当前改革路线或会导致倒退", "避免承诺或倒退", "infeasible")
    if not safe:
        return result("可能耗尽脆弱的统一", "保护统一", "infeasible")
    if getattr(world, "wars", ()) or getattr(world, "threatened", False) or c.get("conflict"):
        return result("本国处于冲突中", "战事缓和后重评", "pending")
    if legitimacy < 25 or Treasury.read(c).emergency:
        return result("合法性或财政储备不足", "先稳定政局与财政", "pending")
    options = [o for o in getattr(world, "options", ()) if o.key == law and o.group == group]
    if len(options) != 1:
        return result("没有唯一可核验的立法选项")
    opt = options[0]
    if not opt.valid and not (progress and _busy_only(opt.why_not)):
        return result(opt.why_not or "当前不能制定该法", "等待法律前置或政治支持", "infeasible")
    odds = (opt.success, opt.advance, opt.stall, opt.debate)
    if any(not amount(x) or not 0 <= x <= 1 for x in odds) or abs(sum(odds) - 1) > .02:
        return result("请愿法案的检查点概率不可读")
    observed = _checkpoint(data, *odds)
    reason = politics.institution_block(world, opt)
    if reason:
        return result(reason, "先补足行政能力", "pending")
    quote = trade_reform.estimate(world, opt, petition=not new)
    if quote and not quote.allowed:
        return result(quote.reason, "先核对贸易改革后的税收与权威", "pending")
    cost = politics.law_cost(world, opt)
    if cost.bureaucracy is None or cost.weekly is None:
        return result("立法成本不可核验")
    if cost.bureaucracy:
        pending = institutions.pending_bureaucracy(world) if world.institution_details else 0
        buffer = profile(world).get("institution_bureaucracy_buffer", 500)
        if pending is None or (c.get("bureaucracy") or 0) < cost.bureaucracy + pending + buffer:
            return result("扣除已承诺负担后官僚不足", "先补足行政能力", "pending")
    if cost.weekly and not Treasury.read(c).covers(cost.weekly):
        return result("预算不足以承担新法支出", "先稳定财政", "pending")
    # The three-stage heuristic orders candidates. It is not a measured
    # probability of completing this petition within its time limit.
    score = data["policy_score"] = politics.pass_chance(opt)
    threshold = max(.35, politics.fallback_min_pass(world)) if new else politics.fallback_min_pass(world)
    if score < threshold or opt.success <= 0 or opt.stall >= .70 or opt.success + opt.advance < .10:
        return result(f"{observed}，推进或支持不足", "等待支持提升", "infeasible")

    expected = _estimate(group, legitimacy, opt.success, opt.advance, bonus=bonus)
    wait = _current_days(progress, legitimacy, bonus) if progress else 0
    if blocked:
        # Cooldowns are exclusive month numbers, while journal timeouts count
        # calendar days. The current bill and a cooldown run concurrently.
        until = blocked.get(law, 0)
        if type(until) is not int or not 0 <= until <= 9999 * 12 + 12:
            return result("法律冷却期不可读")
        if until > world.date.year * 12 + world.date.month:
            year, month = divmod(until - 1, 12)
            today = calendar(world.date)
            ready = today.replace(year=year, month=month + 1, day=1)
            wait = max(wait, (ready - today).days)
    data["expected_days"] = expected + wait
    if new and expected + wait + 31 > TERM:
        return result(f"立法及冷却预计需 {expected + wait} 天，五年内难以兑现", "避免新增承诺", "infeasible")
    if wait:
        return result("等待当前立法或冷却结束", "空出立法槽后优先推行", "pending", True)
    return result(f"{observed}，预计需 {expected} 天", "优先推行请愿法律", "pending", True)


def assess(world, entry, blocked=None):
    """Describe actual fulfilment separately from a proposal or pending enactment."""
    days, _ = deadline(entry, calendar(world.date))
    regular = entry.get("key") == PETITION
    known = entry.get("key") in ENTRIES and entry.get("active") is not False and not entry.get("partial")
    info = _assess(world, _entry_law(entry) if known else None, days, bonus=regular, blocked=blocked)
    sponsor = _sponsor(world, entry.get("status")) if known and regular else None
    if sponsor:
        info.update(sponsor=sponsor.name, sponsor_clout=sponsor.clout, sponsor_approval=sponsor.approval)
        if not sponsor.in_gov and info["status"] != "completed":
            info.update(feasible=False, status="infeasible", reason="请愿集团已离开政府", recommendation="等候日志结算")
            return info
    if days is not None and days <= 0 and info["status"] != "completed":
        info.update(feasible=False, status="infeasible", reason="履约期限已过", recommendation="等候日志结算")
        return info
    estimate = info["expected_days"]
    # Once per ordinary petition: three more years at the cost of half the
    # reward. Wait until the last year. Negotiation promises have other costs.
    if (regular and days and days <= 365 and info["feasible"] and estimate
            and (info["status"] != "enacting" or not politics.should_stop(world.country.get("law_enactment") or {}))
            and days < estimate + 31 <= days + EXTENSION):
        choices = [b["name"] for b in entry.get("buttons", ())
                   if _text(b.get("name")) in ("申请延期", "request extension")
                   and b.get("possible") is True and not b.get("cooldown") and not b.get("selected")
                   and b.get("cost") in (0, None)]
        if len(choices) == 1:
            info.update(extension=choices[0], recommendation="申请延期并继续履行请愿")
    return info


def event_plan(world, event, options, *, blocked=None):
    """Compare the petition and the visible compromise before making a promise."""
    eligible, decline, reports = [], None, []
    sponsor = _sponsor(world, event.get("title"))
    for option in options:
        if not option.get("enabled"):
            continue
        kind, law = _offer(event, option)
        if kind == "decline":
            decline = option["option"]
        elif kind != "unknown":
            info = _assess(world, law, TERM, new=True, blocked=blocked)
            if sponsor and not sponsor.in_gov:
                info.update(feasible=False, status="infeasible", reason="请愿集团已离开政府", recommendation="避免新增承诺")
            reports.append(dict(info, option=option["option"], kind=kind))
            if info["feasible"]:
                eligible.append(reports[-1])
    if not eligible:
        return dict(option=decline, law=None, reason="没有可安全履行的请愿", offers=reports)
    best = max(eligible, key=lambda r: (r["policy_score"] if r["policy_score"] is not None else 1,
                                        -(r["expected_days"] or 0), r["kind"] == "accept"))
    return dict(option=best["option"], law=best["law"], reason=best["reason"], offers=reports)


def choose(world, event, options, *, blocked=None):
    return event_plan(world, event, options, blocked=blocked)["option"]


def candidates(gd, world, facts, blocked):
    """Use normal, dated journal/legislation intents and the shared fiscal ledger."""
    journal = world.journal
    if journal.get("complete") is False or journal.get("error"):
        return
    entries = [e for e in journal.get("journal_entries", ())
               if e.get("key") in ENTRIES and e.get("active") is not False and not e.get("partial")]
    counts = Counter(e["key"] for e in entries)
    handles = Counter((e["key"], identity(e)) for e in entries)
    today = calendar(world.date)
    seen = set()
    for entry in sorted(entries, key=lambda e: deadline(e, today)[0] or float("inf")):
        uid = identity(entry)
        if counts[entry["key"]] > 1 and (not uid or handles[entry["key"], uid] != 1):
            continue
        info = assess(world, entry, blocked)
        law, left = info["law"], info["days_left"]
        if not info["feasible"] or info["status"] == "completed":
            continue
        due = f"剩余 {left} 天" if left else "期限未显示"
        if info["extension"]:
            args = dict(entry=entry["key"], button=info["extension"])
            if uid:
                args["instance_id"] = uid
            d = Decision("journal", args, f"{law} 请愿{due}，预计需 {info['expected_days']} 天")
            yield intent(gd, world, d, "日志", 265, conflicts=("journal",))
        if facts.enacting or info["status"] == "enacting" or law in seen or blocked.get(law, 0) > facts.month:
            continue
        seen.add(law)
        opt = next(o for o in world.options if o.key == law)
        d = Decision("enact_law", {"law": law}, f"{info.get('sponsor', '')}请愿{due}，{info['reason']}",
                     info["policy_score"])
        yield intent(gd, world, d, "法律", 245 if left and left <= 365 else 235, key=law,
                     conflicts=("legislation",), cost=politics.law_cost(world, opt),
                     checks=("valid_law", "pass_chance"), source=entry["key"])
