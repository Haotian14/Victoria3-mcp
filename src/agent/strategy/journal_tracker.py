"""Stable identities, game-day observations and compact journal receipts."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from datetime import date as CalendarDate, timedelta
from math import ceil

from agent.game import Date
from agent.strategy.journal_conditions import Conditions, RECOGNIZED, event_roles, number, text


def calendar(day):
    day = Date.parse(day) if isinstance(day, str) else day
    return CalendarDate(day.year, day.month, day.day)


def stamp(day):
    return f"{day.year}.{day.month}.{day.day}"


def gap(row, code, field, reason):
    item = dict(code=code, field=field, reason=reason)
    if item not in row["gaps"]:
        row["gaps"].append(item)


def deadline(raw, today):
    try:
        if raw.get("deadline"):
            end = calendar(str(raw["deadline"]))
            return (end - today).days, stamp(end)
        value = number(raw.get("timeout_days"))
        if value is not None and 0 < value < 365250:
            days = ceil(value)
            return days, stamp(today + timedelta(days=days))
    except (ValueError, OverflowError):
        pass
    return None, None


def progress(raw, spec):
    result = []
    target = number(raw.get("goal_total"))
    value = number(raw.get("progress_value"))
    if raw.get("has_progress") or ("has_progress" not in raw and target and target > 0):
        ratio = number(raw.get("progress_percent"))
        if ratio is not None and ratio > 1:
            ratio /= 100
        if target and value is not None:
            ratio = value / target
        result.append(dict(kind="goal", key="goal", name=text(raw.get("progress")),
                           value=value, target=target, ratio=ratio))
    scripts = spec.get("scripted_progress_bar", ())
    bars = raw.get("bars") or ()
    for index, bar in enumerate(bars):
        if not isinstance(bar, Mapping):
            continue
        key = bar.get("key") or (scripts[0] if len(scripts) == len(bars) == 1 else None)
        value, target = number(bar.get("value")), number(bar.get("max"))
        name = text(bar.get("name"))
        result.append(dict(kind="bar", key=key or name or f"bar_{index}", name=name, value=value,
                           target=target, ratio=value / target if target and value is not None else None))
    return result


def measurement(row):
    return {p["key"]: [p["value"], p["target"]] for p in row["progress"] if p["value"] is not None}


def trends(row, prior, today):
    history = [s for s in prior.get("samples", ()) if s["date"] != row["date"]]
    for p in row["progress"]:
        prev = [(s["date"], s["values"][p["key"]][0]) for s in history
                if p["key"] in s["values"] and s["values"][p["key"]][1] == p["target"]]
        p.update(trend="unmeasured" if p["value"] is None else "new", per_30_days=None, eta_days=None)
        if p["value"] is None or not prev:
            continue
        elapsed = (today - calendar(prev[-1][0])).days
        if elapsed <= 0:
            continue
        change = p["value"] - prev[-1][1]
        p["trend"] = "rising" if change > 0 else "falling" if change < 0 else "steady"
        p["per_30_days"] = round(30 * change / elapsed, 5)
        if change == 0:
            since = today
            for day, old_value in reversed(prev):
                if old_value != p["value"]:
                    break
                since = calendar(day)
            p["steady_days"] = (today - since).days
        elif change > 0 and p["target"] and p["target"] > p["value"]:
            eta = (p["target"] - p["value"]) * elapsed / change
            if 0 < eta < 365250:
                p["eta_days"] = ceil(eta)
    primary = next((p for p in row["progress"] if p["value"] is not None), {})
    row["trend"] = primary.get("trend", "unmeasured")
    row["eta_days"] = primary.get("eta_days")


def identity(raw):
    token = raw.get("instance_id")
    if token is None:
        token = raw.get("id")
    if isinstance(token, bool) or not isinstance(token, (str, int)):
        return ""
    return text(str(token), 120)


def alerts(memory, date, country, index):
    """Cheap weekly comparison. A subsequent record() acknowledges the new observation."""
    data = getattr(memory, "journal", {}) or {}
    today = calendar(date)
    if not data.get("last_complete") or calendar(data["last_complete"]) > today:
        return []
    result, used = [], set()
    before = number(data.get("fragile_unity", getattr(memory, "fragile_unity", None)))
    current = number(country.get("fragile_unity"))
    if country.get("tag") == "CHI" and before is not None and current is not None and current < before:
        result.append(f"脆弱的统一下降 {before:g} → {current:g}")
    previous = data.get("active", {})
    rows = [r for r in index or () if isinstance(r, Mapping) and text_key(r)]
    for raw in sorted(rows, key=lambda e: not bool(identity(e))):
        key, token = text_key(raw), identity(raw)
        days, end = deadline(raw, today)
        match = dict(key=key, instance_id=token, deadline=end, target="", name="")
        ref = _match(match, previous, used)
        if ref:
            used.add(ref)
        old = previous.get(ref, {})
        label = f"{key} #{token}" if token else key
        if not old or (token and token != old.get("instance_id")):
            result.append(f"新增日志或实例变化 {label}")
            continue
        if old.get("deadline") and days is None:
            days = (calendar(old["deadline"]) - today).days
        prior_days = old.get("days_left")
        if prior_days is None and old.get("deadline"):
            prior_days = (calendar(old["deadline"]) - calendar(old["last_seen"])).days
        buttons = number(raw.get("possible_buttons"))
        available = buttons is not None and buttons > old.get("possible_buttons", 0)
        if days is not None and 0 <= days <= 31 and (
                prior_days is None or prior_days > 31 or available or days <= 7 < prior_days):
            result.append(f"{label} 剩余 {days} 天" + ("，有新增可用按钮" if available else ""))
    return list(dict.fromkeys(result))


def _match(row, previous, used):
    """Prefer the game handle, then scope and absolute deadline, never UI position."""
    options = []
    for ref, old in previous.items():
        if ref in used or old["key"] != row["key"]:
            continue
        token = old.get("instance_id")
        if row["instance_id"] and token:
            if token == row["instance_id"]:
                return ref
            continue
        if old.get("target") and row["target"] and old["target"] != row["target"]:
            continue
        distance = 100000
        if row["deadline"] and old.get("deadline"):
            distance = abs((calendar(row["deadline"]) - calendar(old["deadline"])).days)
        options.append((distance, old["name"] != row["name"], ref))
    return min(options)[-1] if options else None


def _resolution(gd, world, old, spec, day):
    """Observe a disappeared objective again without reusing its stale progress."""
    law = old.get("law")
    if law:
        group = gd.laws.get(law, {}).get("group")
        current = world.laws.get(group)
        actual = current.key if current else None
        status = "unknown" if not actual else "law_active" if actual == law else "law_not_active"
        return dict(date=day, status=status, law=law, current_law=actual,
                    enacting=(world.country.get("law_enactment") or {}).get("law"))
    if old["key"] == "je_earn_recognition" and world.country.get("rank") in RECOGNIZED:
        return dict(date=day, status="recognized", rank=world.country["rank"])
    checks = Conditions(gd, world, {}, spec, [])
    met = []
    for path in spec.get("outcomes", ()):
        if path.get("trigger") and path["kind"] in ("complete", "fail"):
            result = checks.evaluate(path["trigger"])
            if result.met is True:
                met.append(dict(kind=path["kind"], facts=list(result.facts)))
    if len(met) == 1:
        return dict(date=day, status=f"{met[0]['kind']}_conditions_met", evidence=met[0]["facts"])
    enacted = {law.key for law in world.laws.values() if law.key}
    paths = [k for choice in old.get("law_paths", ()) for k in choice["options"] if k in enacted]
    if paths:
        return dict(date=day, status="law_path_active", observed_laws=paths)
    return dict(date=day, status="unknown")


def _close(ref, old, checked):
    first = old["first_absence"]
    deadline = old.get("deadline")
    verdict = first["status"] if first["status"] != "unknown" else checked["status"]
    reason = "连续两次完整观测中消失，未将消失认定为成功"
    proof = old.get("met_when_active")
    timely = None
    if old.get("law"):
        met = next((e["date"] for e in (first, checked) if e["status"] == "law_active"), None)
        if proof or met:
            date = proof["date"] if proof else met
            timely = True if deadline and calendar(date) < calendar(deadline) else None
            reason = f"{date} 已核实现行法为 {old['law']}，" + ("早于期限" if timely else "实际通过日未核实")
            verdict = "law_active" if first["status"] == "law_active" else "law_observed_active"
        elif verdict == "law_not_active":
            reason = f"条目消失后实测现行法仍非 {old['law']}，不能断言是超时还是撤销"
        else:
            reason = "条目消失后仍未读到对应法律组，履约结果未知"
    elif verdict == "recognized":
        reason = "日志消失后，已从国家位阶核实获得认可"
    elif old.get("outcome_event"):
        event = old["outcome_event"]
        verdict = event["kind"] + "_event_observed"
        reason = f"已观察到对应的结局事件 {event['key']}，不推断其选项效果"
    elif proof or verdict.endswith("_conditions_met"):
        reason = "已核实结局条件，具体事件是否结算仍需回执"
        if verdict == "unknown" and proof:
            verdict = "complete_conditions_met"
    elif verdict == "law_path_active":
        reason = "已核实一项可选法律生效，其他结局条件及实际结果仍待核实"
    return dict(id=ref, key=old["key"], instance_id=old.get("instance_id"), name=old["name"],
                active=False, date=checked["date"], last_seen=old["last_seen"], missing_since=first["date"],
                law=old.get("law"), initial_deadline=old.get("initial_deadline"), deadline=deadline,
                extension=old.get("extension"), by_deadline=timely, outcome=verdict, reason=reason,
                met_when_active=proof, first_absence=first, confirmation=checked, outcome_event=old.get("outcome_event"),
                law_paths=old.get("law_paths", []), last_action=old.get("last_action"), receipts=old.get("receipts", []))


def begin(gd, world, memory, library, urgent):
    """A partial interrupt scan can refresh evidence, but cannot retire a case."""
    today, day = calendar(world.date), str(world.date)
    earlier = getattr(memory, "journal", {}) or {}
    if earlier.get("date") and calendar(earlier["date"]) > today:
        earlier = {}
    previous = earlier.get("active", {})
    journal = world.journal or {}
    raw_entries = journal.get("journal_entries")
    scanned = isinstance(raw_entries, (list, tuple))
    entries = [e for e in raw_entries or () if isinstance(e, Mapping)] if scanned else []
    complete = bool(scanned and not urgent and not world.events and not journal.get("error")
                    and journal.get("complete", True) and len(entries) == len(raw_entries)
                    and all(text_key(e) for e in entries))
    report = dict(date=day, complete=complete, entries=[], closed=[], missing=[], events=[], gaps=[],
                  sequence=earlier.get("sequence", 0))
    if library.get("error"):
        gap(report, "catalog", "journal_entries.json", library["error"])
    if not scanned or journal.get("error") or (not urgent and not world.events and not complete):
        gap(report, "observation", "journal_entries", "本次未取得完整日志清单，保留已跟踪实例")
    seen_keys = {text_key(e) for e in entries}
    for key in sorted((world.journal_keys or set()) - seen_keys):
        entries.append({"key": key, "partial": True})
        report["complete"] = False
        gap(report, "observation", key, "活动键存在，详细清单中没有该条目")
    counts = Counter(text_key(e) for e in entries)
    handles = Counter((text_key(e), identity(e)) for e in entries)
    rows, used = [], set()
    # Handle-bearing rows first so a partially observed instance cannot steal
    # the matching previous record from its fully identified sibling.
    for raw in sorted(entries, key=lambda e: not bool(identity(e))):
        key, token = text_key(raw), identity(raw)
        spec = library["entries"].get(key, {})
        ambiguous = counts[key] > 1 and (not token or handles[key, token] != 1)
        days, end = deadline(raw, today)
        target = "|".join(str(raw[k]) for k in ("target", "law", "group") if raw.get(k))
        name = text(raw.get("name")) or text(spec.get("name")) or key or "未识别的日志"
        row = dict(key=key, instance_id=token or None, name=name, target=target, date=day, active=True,
                   ambiguous=ambiguous, days_left=days, deadline=end, progress=progress(raw, spec),
                   actions=[], options=[], gaps=[], next_review=str(world.date.next_month()))
        ref = _match(row, previous, used)
        if ref is None:
            report["sequence"] += 1
            ref = f"{key or 'unknown'}#{report['sequence']}"
        prior = previous.get(ref, {})
        used.add(ref)
        row.update(id=ref, first_seen=prior.get("first_seen", day), last_seen=day,
                   last_action=prior.get("last_action"), previous_review=prior.get("last_seen"),
                   obstruction=prior.get("obstruction"),
                   observations=prior.get("observations", 0) + int(prior.get("last_seen") != day))
        row["initial_deadline"] = prior.get("initial_deadline") or end
        row["extension"] = prior.get("extension")
        if end and prior.get("deadline"):
            added = (calendar(end) - calendar(prior["deadline"])).days
            if added > 2:
                confirmed = any(r["kind"] == "journal" and r.get("status") == "applied"
                                and r.get("button") in ("申请延期", "Request Extension")
                                for r in prior.get("receipts", ()))
                row["extension"] = dict(date=day, days=added, confirmed=confirmed)
        if ambiguous:
            gap(row, "identity", "instance_id", "同类实例无法唯一定位，禁止操作日志按钮")
        if not key or raw.get("partial"):
            gap(row, "observation", "entry", "条目字段缺失，不推断操作目标")
        for field in raw.get("unavailable") or ():
            gap(row, "observation", str(field), "游戏未返回此字段，保持未知")
        if not spec:
            gap(row, "catalog", key or "key", "静态目录无此条目，按实时描述、进度及选项重评")
        if not end and (raw.get("can_timeout") or spec.get("timeout")):
            gap(row, "observation", "timeout_days", "可能超时，缺少实时剩余天数，不能按脚本初始期限重算")
        if (spec.get("scripted_progress_bar") and not raw.get("bars")) or any(
                p["value"] is None for p in row["progress"]):
            gap(row, "observation", "progress", "进度条未完整读回")
        trends(row, prior, today)
        rows.append((raw, spec, row, prior))
        report["entries"].append(row)
    if world.events:
        # An event may arrive immediately after its parent disappears from
        # the active list. Never infer a case when several instances match.
        cases = {**previous, **{row["id"]: row for row in report["entries"]}}
        for event in world.events:
            matches = {(ref, role) for ref, case in cases.items()
                       for key, role in event_roles(library["entries"].get(case["key"], {}))
                       if key == event.get("key")}
            if len(matches) == 1:
                ref, role = matches.pop()
                report["events"].append(dict(id=ref, kind=role, date=day, key=event["key"], event_id=event.get("id")))
    if report["complete"]:
        for ref, old in previous.items():
            if ref in used or old["last_seen"] == day:
                continue
            # Require two independent complete observations for disappearance.
            checked = _resolution(gd, world, old, library["entries"].get(old["key"], {}), day)
            first = old.get("first_absence")
            if not first or first["date"] == day:
                report["missing"].append(dict(id=ref, key=old["key"], missing_since=day, evidence=checked))
                continue
            report["closed"].append(_close(ref, old, checked))
    return report, rows


def text_key(raw):
    key = raw.get("key")
    return key.strip() if isinstance(key, str) and not key.startswith("\x01") else ""


def _remember_urban(row, keep, previous):
    info = row.get("urbanization")
    if not info:
        if previous.get("urban_work"):
            keep["urban_work"] = previous["urban_work"]
        return
    pending = list(info["pending"])
    added = Counter()
    for action in row["actions"]:
        evidence = action.get("contribution")
        if not evidence or action.get("result") != "applied" or evidence["before"] is None:
            continue
        key = evidence["state"], action["args"]["building"]
        added[key] += 1
        pending.append(dict(id=action["id"], date=row["date"], state=key[0], building=key[1],
                            before=evidence["before"], expected_level=evidence["baseline_levels"] + added[key]))
    keep["urban_work"] = pending[-16:]


def record(memory, plan, batch=None):
    """Commit an actual observation, then execution receipts, never a preview."""
    report = plan.ledger.get("journal")
    if not report:
        return
    data = getattr(memory, "journal", {}) or {}
    day = report["date"]
    if data.get("date") and calendar(data["date"]) > calendar(day):
        data = {}
    data.update(date=day, sequence=report["sequence"])
    if report["complete"]:
        data["last_complete"] = day
        if report.get("boxer_monitor"):
            data["boxer_monitor"] = dict(report["boxer_monitor"])
        else:
            data.pop("boxer_monitor", None)
    if report.get("fragile_unity") is not None:
        data["fragile_unity"] = report["fragile_unity"]
    active = data.setdefault("active", {})
    closed = data.setdefault("closed", [])
    for item in report["missing"]:
        if item["id"] in active:
            active[item["id"]]["first_absence"] = item["evidence"]
    for item in report["closed"]:
        if active.pop(item["id"], None):
            closed.append(deepcopy(item))
    if len(closed) > 32 or report["closed"]:
        from agent.strategy.journal_crises import closed_boxer
        if outcome := closed_boxer(data):
            data["boxer_outcome"] = outcome
    del closed[:-32]
    received = {candidate.key: result for candidate, result in zip(plan.approved, batch or ())}
    for row in report["entries"]:
        previous = active.get(row["id"], {})
        keep = {k: row[k] for k in ("key", "instance_id", "name", "target", "first_seen", "last_seen",
                                     "observations", "initial_deadline", "extension", "decision", "reason", "next_review")}
        keep["deadline"] = row["deadline"] or previous.get("deadline")
        keep["obstruction"] = row.get("obstruction")
        if row.get("employment") and row["employment"]["peasant_share"] is not None:
            keep["peasant_share"] = row["employment"]["peasant_share"]
        elif previous.get("peasant_share") is not None:
            keep["peasant_share"] = previous["peasant_share"]
        keep["days_left"] = row["days_left"]
        keep["possible_buttons"] = sum(o["possible"] for o in row["options"])
        keep["law"] = (row.get("petition") or {}).get("law") or previous.get("law")
        if row.get("law_paths") or previous.get("law_paths"):
            keep["law_paths"] = row.get("law_paths") or previous["law_paths"]
        keep["met_when_active"] = previous.get("met_when_active")
        keep["outcome_event"] = previous.get("outcome_event")
        if row["decision"] == "await_resolution" and not keep["met_when_active"]:
            keep["met_when_active"] = dict(date=day, goal=row["goal"])
        samples = previous.get("samples", [])
        if measurement(row):
            samples = [s for s in samples if s["date"] != day]
            samples.append(dict(date=day, values=measurement(row)))
        keep["samples"] = samples[-7:]
        keep["last_action"] = previous.get("last_action")
        receipts = keep["receipts"] = previous.get("receipts", [])
        sent = keep["sent"] = previous.get("sent", {})
        for action in row["actions"]:
            if action["status"] != "approved":
                continue
            key = action["id"]
            result = received.get(key)
            single = action["kind"] in ("journal", "decision")
            if result is None:
                if single and batch is None:
                    sent.setdefault(key, "pending")
                continue
            status = getattr(result.status, "value", result.status)
            action["result"] = status
            keep["last_action"] = row["last_action"] = dict(date=day, id=key, kind=action["kind"], status=status)
            receipt = dict(keep["last_action"], button=action["args"].get("button"),
                           detail=text(getattr(result, "detail", ""), 120))
            if receipt not in receipts:
                receipts.append(receipt)
            del receipts[:-8]
            if single:
                if status in ("applied", "noop", "unknown"):
                    sent[key] = status
                else:
                    sent.pop(key, None)
        if row.get("urbanization") or previous.get("urban_work"):
            _remember_urban(row, keep, previous)
        active[row["id"]] = keep
    for event in report.get("events", ()):
        if event["id"] in active and event["kind"] in ("complete", "fail", "timeout"):
            for item in plan.approved:
                if item.kind != "event" or item.args.get("event_id") != event.get("event_id"):
                    continue
                if result := received.get(item.key):
                    event.update(option=item.args["option"], reason=item.decision.why,
                                 result=getattr(result.status, "value", result.status))
            active[event["id"]]["outcome_event"] = dict(event)
    memory.journal = data
