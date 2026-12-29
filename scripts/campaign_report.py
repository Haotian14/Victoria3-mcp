"""从战役和财政记录重建可比较的阶段报告，不连接游戏。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent.campaign import Date, LOGS, active_log_lines, latest, load_json, log_join, valid_label  # noqa: E402
from agent.legacy_history import resolve_history  # noqa: E402

METRICS = ("date", "gdp", "gdp_per_capita", "money", "investment_pool", "balance", "population", "sol", "radicals",
           "radical_share", "loyalists", "construction", "construction_used", "government_construction_used",
           "private_construction_used", "literacy", "innovation", "innovation_cap", "bureaucracy",
           "legitimacy", "researching", "fragile_unity", "opium_conceded", "rank_name")
PRESSURE = {"wood": 1.2, "tools": 1.55, "iron": 1.55, "paper": 1.2, "grain": 1.2, "meat": 2.0}
CONSTRUCTION = ("construction", "construction_used", "government_construction_used", "private_construction_used")
OPIUM_RESULTS = {"unknown": "未决，证据不足", "not_triggered": "截至观测未见触发",
                 "conceded": "主动让步", "resisting": "抵抗，结局未确认",
                 "defeat": "事件战败", "victory": "事件胜利"}
WAR_LOSSES = {"confirmed": "战时有损失", "uncertain": "战时损失待核实",
              "not_observed": "未见已兑现损失", "unknown": "损失未知"}


def data(path, state=None, *, stream="months", damaged=None):
    # The writer may be in the middle of a UTF-8 character at EOF.
    for line in active_log_lines(path, state, stream=stream):
        if not line.endswith(b"\n") or not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("无效日志记录")
        except ValueError:
            if damaged is None:
                raise
            damaged[stream] += 1
            continue
        yield row


def values(row):
    out = {k: row.get(k) for k in METRICS}
    if row.get("population"):
        for item, key in (("radical_share", "radicals"), ("gdp_per_capita", "gdp")):
            if row.get(key) is not None:
                out[item] = row[key] / row["population"]
    return out


def summarize(start, end, fiscal, *, label, seconds, actions):
    # A corrected plan can produce two observations of the same month. Include
    # both in the fiscal safety audit but count each month only once for markets.
    observations = [m for m in fiscal if m.get("cadence") == "monthly"]
    monthly = list({m["date"].rsplit(".", 1)[0]: m for m in observations}.values())
    safe = [m for m in fiscal if m.get("credit_max") is not None and m.get("credit_left") is not None]
    allocations = [m for m in monthly if all(m.get(k) is not None for k in CONSTRUCTION)]
    # The game rounds all three point totals to two decimals independently.
    mismatches = [m["date"] for m in allocations if abs(m["government_construction_used"]
                  + m["private_construction_used"] - m["construction_used"]) > 0.02]
    periods = Date.parse(end["date"]).months_since(Date.parse(start["date"]))
    changed = {k: v for k, v in (end.get("law_keys") or {}).items()
               if start.get("law_keys") and v != start["law_keys"].get(k)}
    ratios = {}
    for good, cap in PRESSURE.items():
        orders = [m["goods"][good] for m in monthly if good in (m.get("goods") or {})]
        observed = [o for o in orders if o.get("buy") is not None and o.get("sell") is not None]
        ratios[good] = dict(limit=cap, months_observed=len(observed),
                            above=sum(o["buy"] > cap * o["sell"] for o in observed))
    by_kind = {}
    for outcome in actions:
        for kind, counts in outcome.items():
            by_kind.setdefault(kind, Counter()).update(counts)
    use = [m["construction_used"] / m["construction"] for m in monthly
           if m["date"].rsplit(".", 1)[0] != start["date"].rsplit(".", 1)[0]
           and m.get("construction") and m.get("construction_used") is not None]
    gain = {}
    first, last = values(start), values(end)
    for k in ("gdp", "population", "gdp_per_capita", "construction"):
        if periods and first.get(k) and last.get(k) is not None:
            gain[k] = last[k] / first[k] - 1
    return dict(label=label, months=periods, monthly_records=len(monthly),
                repeated_observations=len(observations) - len(monthly), seconds=seconds,
                start=first, end=last, growth=gain, changed_laws=changed,
                construction_samples=len(allocations), allocation_discrepancies=mismatches,
                utilization_samples=len(use), avg_utilization_excluding_opening=mean(use) if use else None,
                fiscal_records=len(fiscal), debt_observations=len(safe),
                negative_credit=sum(m["credit_max"] - m["credit_left"] > 1 for m in safe),
                defaults=sum(bool(m.get("in_default") or m.get("bankrupt")) for m in fiscal),
                minimum_cash=min((m["money"] for m in fiscal if m.get("money") is not None), default=None),
                lowest_sol=min((m["sol"] for m in fiscal if m.get("sol") is not None), default=None),
                pressure=ratios, outcomes=by_kind)


def snapshot(folder, date):
    for path in (folder / f"year-{date.year}.json", folder / "opening.json"):
        if path.exists():
            try:
                row = load_json(path)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue  # Optional snapshot still being written.
            if row.get("date") == str(date):
                return row
    return {}


def construction_history(folder, start, end, fiscal, *, opening=None, endpoints=()):
    """Installed points, actually used points, sectors and cash by year boundary."""
    by_month = {m["date"].rsplit(".", 1)[0]: m for m in fiscal if m.get("cadence") == "monthly"}
    records = {**{m["date"].rsplit(".", 1)[0]: m for m in endpoints}, **by_month}
    if opening:
        records[str(start).rsplit(".", 1)[0]] = opening
    records[end["date"].rsplit(".", 1)[0]] = end
    samples = []
    for m in sorted(records.values(), key=lambda row: Date.parse(row["date"])):
        date = Date.parse(m["date"])
        if samples and date.month != 1 and m is not end:
            continue
        levels = (m.get("building_levels") or {}).get("building_construction_sector")
        if levels is None or any(m.get(k) is None for k in CONSTRUCTION):
            snap = snapshot(folder, date)
            m = {**snap, **m}
            states = snap.get("states")
            if levels is None and states and all(s.get("buildings") is not None for s in states):
                sectors = [b.get("levels") for s in states for b in s["buildings"]
                           if b.get("building") == "building_construction_sector"]
                if None not in sectors:
                    levels = sum(sectors)
        period = [v["balance"] for v in by_month.values()
                  if Date.parse(v["date"]).year == date.year - 1 and v.get("balance") is not None]
        previous = samples[-1]["capacity"] if samples else None
        growth = m["construction"] - previous if previous is not None and m.get("construction") is not None else None
        samples.append(dict(date=m["date"], capacity=m.get("construction"), used=m.get("construction_used"),
                            government=m.get("government_construction_used"), private=m.get("private_construction_used"),
                            sectors=levels, growth=growth, money=m.get("money"), pool=m.get("investment_pool"),
                            previous_year_samples=len(period), previous_year_balance=mean(period) if period else None))
    return samples


def expansion_audit(fiscal, runs):
    """Compare observed work, unspent investment and actual sector orders.

    A growth warning needs a complete year of samples. A stock is expressed
    in weeks of the observed reimbursements, never as government revenue.
    """
    def month(day):
        date = Date.parse(day)
        return date.year * 12 + date.month

    samples = {month(r["date"]): r for r in fiscal if r.get("cadence") == "monthly"}
    totals = [z for z in samples.values() if all(z.get(k) is not None for k in CONSTRUCTION)
              and z["construction"] > 0]
    used = sum(z["construction_used"] for z in totals)
    available = sum(z["construction"] for z in totals)
    private = sum(z["private_construction_used"] for z in totals)
    stress, measured, longest, streak = [], 0, 0, 0
    for at in sorted(samples):
        window = [samples.get(i) for i in range(at - 12, at + 1)]
        if (not all(row and row.get("construction") and row.get("construction_used") is not None
                    and row.get("investment_income") is not None for row in window)
                or window[-1].get("investment_pool") is None):
            streak = 0
            continue
        period = window[1:]
        cost = mean(row["investment_income"] for row in period)
        if cost <= 0:
            streak = 0
            continue
        measured += 1
        coverage = window[-1]["investment_pool"] / cost
        growth = window[-1]["construction"] / window[0]["construction"] - 1
        utilization = sum(row["construction_used"] for row in period) / sum(row["construction"] for row in period)
        if coverage >= 52 and growth < .005 and utilization >= .95:
            stress.append(window[-1]["date"])
            streak += 1
            longest = max(streak, longest)
        else:
            streak = 0
    reasons, applied, months = Counter(), Counter(), set()
    latest, observed = None, 0
    for row in runs:
        if month(row["start"]) not in samples:
            continue
        review = (row.get("construction") or {}).get("expansion")
        if review is not None:
            observed += 1
            reasons.update(review.get("rejected", {}))
        for receipt in row.get("receipts") or []:
            if (receipt.get("status") == "applied" and receipt.get("kind") in ("set_pm", "build")
                    and (receipt.get("args") or {}).get("building") == "building_construction_sector"):
                applied[receipt["kind"]] += 1
                latest = receipt.get("date") or row["start"]
                months.add(month(latest))
    return dict(samples=len(totals),
                mean_used=used / len(totals) if totals else None,
                point_utilization=used / available if available else None,
                private_share=private / used if used else None,
                months_below_80pct=sum(z["construction_used"] < z["construction"] * .80 for z in totals),
                measured_windows=measured, backlog_months=len(stress), longest_backlog_months=longest,
                first_backlog=stress[0] if stress else None, last_backlog=stress[-1] if stress else None,
                sector_receipts=dict(applied), last_sector_change=latest, sector_action_months=len(months),
                decision_samples=observed, rejected_candidates=dict(reasons))


def _opium_actions(runs):
    """Prefer dated execution receipts over older monthly log tails. Ignore previews."""
    actions = []
    for run in runs:
        seen = set()
        rows = [(r.get("date") or run["start"], r.get("kind"), r.get("action") or "", r.get("args") or {}, "receipt")
                for r in run.get("receipts") or [] if r.get("status") == "applied"]
        rows += [(run["start"], None, line.strip(), {}, "log")
                 for line in run.get("log") or [] if line.strip().startswith("✓ ")]
        for day, kind, text, args, source in rows:
            code = None
            if kind == "event" or text.startswith("✓ 事件 "):
                match = re.match(r"^(?:✓\s*)?(?:(?:事件|Event)\s+)?(opium_wars\.[134])\b", text)
                if match:
                    code = match[1]
                    if code == "opium_wars.1":
                        if re.search(r"我们不能得罪|we cannot risk the ire of|opium_wars\.1\.b\b", text, re.I):
                            code += ".b"
                        elif re.search(r"我们得做点什么|we have to do something|opium_wars\.1\.a\b", text, re.I):
                            code += ".a"
            elif kind == "journal" and args.get("entry") == "je_opium_obsession":
                if args.get("button") in ("禁止鸦片贸易", "Ban the Opium Trade"):
                    code = "ban"
                elif args.get("button") in ("取消鸦片禁令", "Remove the Ban on Opium"):
                    code = "unban"
            elif text.startswith(("✓ je_opium_obsession 的按钮「禁止鸦片贸易」",
                                  "✓ je_opium_obsession 的按钮「Ban the Opium Trade」")):
                code = "ban"
            elif text.startswith(("✓ je_opium_obsession 的按钮「取消鸦片禁令」",
                                  "✓ je_opium_obsession 的按钮「Remove the Ban on Opium」")):
                code = "unban"
            elif kind == "white_peace" and args.get("command") == "accept":
                code = "peace_accept"
            if code and code not in seen:
                actions.append(dict(date=day, code=code, source=source))
                seen.add(code)
    return actions


def _british_opponent(war, tag):
    """A coalition member on our own side is not an opponent."""
    if isinstance(war, dict):
        attackers, defenders = [{row.get("tag") for row in war.get(side) or [] if isinstance(row, dict)}
                                for side in ("attackers", "defenders")]
        for own, enemy in ((attackers, defenders), (defenders, attackers)):
            if tag in own:
                return "GBR" in enemy
        name = war.get("name") or ""
    else:
        name = str(war)
    return bool(re.search(r"大不列颠|英国|Great Britain|British|\bGBR\b", name, re.I))


def _war_audit(samples, tag, end_date):
    """Separate a peace proposal, current shared regions and historically enforced losses."""
    observed, fighting, british = set(), set(), set()
    losses, regions, offers, uncertain = {}, {}, set(), set()
    last = first_war = last_war = None
    for sample in samples:
        wars, day = sample.get("wars"), sample["date"]
        if not isinstance(wars, list):
            continue
        if wars:
            first_war = first_war or day
            last_war = day
        if sample.get("cadence") == "monthly" and day != end_date:
            key = day.rsplit(".", 1)[0]
            observed.add(key)
            if wars:
                fighting.add(key)
            if any(_british_opponent(w, tag) for w in wars):
                british.add(key)
        last = dict(date=day, active=bool(wars))
        for war in wars:
            if not isinstance(war, dict):
                continue
            if war.get("peace_offered") is True and war.get("white_peace") is True:
                offers.add(day)
            if war.get("confirmed_loss") is True or war.get("no_losses") is False:
                losses.setdefault("confirmed", dict(date=day, name="已确认本方损失"))
            for field in ("timer_goals", "executed_against_player", "goals"):
                for goal in war.get(field) or []:
                    if not isinstance(goal, dict):
                        continue
                    target = goal.get("target")
                    if field == "executed_against_player":
                        if target and target != tag:
                            continue
                    elif target != tag or not (goal.get("executed") is True or goal.get("timer") is True):
                        continue
                    name = goal.get("name") or "已兑现目标"
                    holder = goal.get("holder")
                    losses.setdefault((name, holder), dict(date=day, source=field, name=name, holder=holder, target=tag))
            shared = list(war.get("shared_regions") or [])
            ports = war.get("treaty_ports") or {}
            for owner, entries in ports.items():
                for region in entries or []:
                    if isinstance(region, dict):
                        shared.append({**region, "owner": owner, "is_port": True})
            for region in shared:
                if not isinstance(region, dict):
                    continue
                key = (region.get("owner"), region.get("region"), region.get("name"), region.get("is_port"))
                regions.setdefault(key, {**region, "date": day})
            if (war.get("settlement_error") or war.get("hostile_port") or shared or None in ports.values()
                    or (war.get("enforced_by_timer") and war.get("settlement_clear") is not True)):
                uncertain.add(day)
    # Older logs can contain a white offer and no_losses=true *after* a
    # territory was transferred. Silence is never proof of intact borders.
    status = "unknown" if first_war or not observed else "not_observed"
    if uncertain:
        status = "uncertain"
    if losses:
        status = "confirmed"
    return dict(observed_months=len(observed), war_months=len(fighting), british_months=len(british),
                first_war=first_war, last_war=last_war, last_observation=last,
                white_offers=sorted(offers, key=Date.parse), loss_status=status,
                loss_evidence=list(losses.values()), shared_regions=list(regions.values()),
                first_uncertain=min(uncertain, key=Date.parse, default=None))


def opium_audit(opening, end, fiscal, runs, *, tag="CHI", continuous=True):
    """Audit a bounded window. Successful button presses do not establish a journal outcome."""
    start, finish = Date.parse(opening["date"]), Date.parse(end["date"])
    actions = [r for r in _opium_actions(runs) if start <= Date.parse(r["date"]) <= finish]
    codes = {item["code"] for item in actions}
    samples = [opening, *fiscal, *(r.get("metrics") or {} for r in runs), end]
    samples = sorted((r for r in samples if r.get("date") and start <= Date.parse(r["date"]) <= finish),
                     key=lambda r: Date.parse(r["date"]))
    monthly = {m["date"].rsplit(".", 1)[0]: m for m in samples
               if m.get("cadence") == "monthly" and m["date"] != end["date"]}
    elapsed = finish.months_since(start)
    flags = ("opium_conceded", "opium_target", "opium_penalty", "lost_opium_wars", "opium_won", "opium_started")
    first = {field: next((r["date"] for r in samples if r.get(field) is True), None) for field in flags}
    progress = None
    for row in samples:
        entry = (row.get("journal_progress") or {}).get("je_opium_obsession")
        if isinstance(entry, dict):
            progress = dict(date=row["date"], value=entry.get("progress_value"), target=entry.get("goal_total"),
                            timeout_days=entry.get("timeout_days"))
    lost = bool(first["lost_opium_wars"] or "opium_wars.4" in codes)
    won = bool(first["opium_won"] or "opium_wars.3" in codes)
    conceded = bool(first["opium_conceded"] or "opium_wars.1.b" in codes)
    resisted = bool(first["opium_target"] or progress or codes & {"opium_wars.1.a", "ban", "unban"})
    warnings = []
    if (won and lost) or (conceded and (won or lost or resisted)):
        outcome = "unknown"
        warnings.append("危机证据相互冲突，需核对事件与读档顺序")
    elif lost:
        outcome = "defeat"
    elif won:
        outcome = "victory"
    elif conceded:
        outcome = "conceded"
    elif resisted:
        outcome = "resisting"
    elif ("opium_wars.1" not in codes and not any(first.values()) and continuous
          and opening["date"] == "1836.1.1" and len(monthly) == elapsed
          and all(m.get(f) is False for m in [*monthly.values(), end] for f in flags[:4])):
        outcome = "not_triggered"
        warnings.append("仅表示观察期内未见触发，无法证明以后不会触发")
    else:
        outcome = "unknown"
    war = _war_audit(samples, tag, end["date"])
    if war["observed_months"] < elapsed or not continuous:
        warnings.append("月初战争观测不全")
        if war["loss_status"] == "not_observed":
            war["loss_status"] = "unknown"
    if "peace_accept" in codes:
        warnings.append("接受和约不代表危机胜利或收回已失领土")
    used = [m["construction_used"] for m in monthly.values() if m.get("construction_used") is not None]
    income, refund = end.get("income"), end.get("investment_income")
    return dict(outcome=outcome, first_seen=first, actions=actions, ban_progress=progress,
                war=war, warnings=warnings, weekly_income=income,
                income_excluding_investment=income - refund if income is not None and refund is not None else None,
                avg_construction_used=mean(used) if used else None, construction_months=len(used))


def _timeline(state, summary, runs, fiscal):
    """Reconcile actual month crossings with financial readbacks, never the target length."""
    finals = defaultdict(list)
    for row in fiscal:
        if row.get("cadence") == "final":
            finals[row["date"]].append(row)
    fields = ("gdp", "money", "population", "construction", "construction_used", "sol", "balance")
    unmatched, uncertain, recovered = [], [], []
    receipts, totals = Counter(), Counter()
    for row in runs:
        end = row.get("end")
        if end and Date.parse(end).months_since(Date.parse(row["start"])) == 1:
            metric = row.get("metrics") or {}
            if not any(all(metric.get(k) is not None and metric[k] == f.get(k) for k in fields)
                       for f in finals[end]):
                unmatched.append(end)
        if row.get("endpoint_recovered"):
            recovered.append(end)
        for counts in (row.get("actions") or {}).values():
            totals.update(counts)
        for action in row.get("receipts") or []:
            receipts["recovered"] += int(bool(action.get("recovered")))
            if action.get("status") == "unknown":
                day, key = action.get("date"), action.get("id")
                matches = [r.get("status") for r in summary["reconciled"] if day and key
                           and r.get("date") == day and r.get("item") == key]
                uncertain.append(dict(date=day, id=key, kind=action.get("kind"),
                                      readback=matches[0] if len(matches) == 1 else None))
    resolved = sum(item["readback"] in ("applied", "not_sent") for item in uncertain)
    unmatched_count = max(totals["unknown"], len(uncertain)) - resolved
    aligned = (summary["months"] > 0 and not unmatched and not summary["discontinuities"]
               and not summary["damaged_lines"] and not summary["missing_endpoint_metrics"]
               and summary["monthly_records"] == summary["completed_months"] == summary["months"])
    return dict(controller_status=state.get("status"), controller_date=state.get("date"),
                observed_months_verified=aligned, fiscal_records_by_cadence=dict(Counter(
                    row.get("cadence") or "unknown" for row in fiscal)),
                matched_endpoints=summary["completed_months"] - len(unmatched),
                unmatched_endpoints=unmatched, recovered_endpoints=recovered,
                snapshot_retries=sum(r.get("snapshot_retries") or 0 for r in runs),
                receipt_totals=dict(totals), inline_readbacks=receipts["recovered"],
                initially_unknown=uncertain, unresolved_count=unmatched_count,
                final_save_warning=state.get("final_save_warning"))


def report(label, months=None, logs=LOGS, from_year=None, *, opium=False):
    folder = logs / "campaigns" / valid_label(label)
    state = resolve_history(folder, load_json(folder / "status.json"))
    if not state.get("first"):
        raise ValueError(f"{label} 暂无已确认的开局日期")
    first = Date.parse(state["first"])
    start = Date(from_year, 1, 1) if from_year else first
    if months is not None and months <= 0:
        raise ValueError("--months 必须大于零")
    if start.months_since(first) < 0:
        raise ValueError(f"{label} 从 {first} 开始，无法回溯到 {start}")
    damaged = Counter()
    runs = []
    previous = None
    for row in data(folder / "months.jsonl", state, damaged=damaged):
        date = Date.parse(row["start"])
        offset = date.months_since(start)
        finish = Date.parse(row.get("end") or row["start"])
        # Check the full journal before clipping. A later reload may have
        # superseded months that were already present in the requested range.
        if months is None or offset < months:
            if ((previous and date < previous and previous > start and not log_join(state, previous, date))
                    or (finish < date and date >= start)):
                raise ValueError(f"{label} 月度记录回退至 {date}，无法区分读档前后的样本")
            if offset >= 0 and (months is None or finish.months_since(start) <= months):
                runs.append(row)
        previous = finish
    actual = Date.parse(runs[0]["start"]) if runs else Date.parse(state.get("date") or state["first"])
    if not runs and actual.months_since(start) != 0:
        raise ValueError(f"{label} 还没有所选时间段的月度记录")
    if actual.months_since(start) == 0:
        start = actual  # A fast clock can pause a day or two after January 1.
    gaps, endpoints, resumed = [], [], []
    missing_metrics = []
    completed = 0
    cursor = start
    interrupted = False
    for row in runs:
        date = Date.parse(row["start"])
        finish = Date.parse(row.get("end") or row["start"])
        delta = finish.months_since(date)
        if (date != cursor and not log_join(state, cursor, date)) or delta > 1:
            gaps.append(row["start"])
        if delta:
            metrics = row.get("metrics") or {}
            if metrics.get("date") not in (None, row["end"]):
                raise ValueError(f"{label} 月末指标与 {row['end']} 不匹配")
            if not metrics:
                missing_metrics.append(row["end"])
            completed += int(delta == 1)
            endpoints.append({**metrics, "date": row["end"]})
            if interrupted and date == cursor and delta == 1:
                resumed.append(row["start"])
        interrupted = bool(row.get("stopped") and not row["stopped"].startswith("已走满") and not delta)
        cursor = finish
    upper = Date.parse(endpoints[-1]["date"]) if endpoints else start
    if state.get("date") and Date.parse(state["date"]) < upper:
        state = resolve_history(folder, load_json(folder / "status.json"))
        current = Date.parse(state["date"])
        if endpoints and log_join(state, upper, current):
            # An exact disk date can be a day earlier than the historical
            # pause. Never assign the later day's readings to the loaded save.
            upper = current
            endpoints[-1] = {**(state.get("signature") or {}), "date": str(current)}
        elif current < upper:
            raise ValueError(f"{label} 当前日期早于日志端点 {upper}，可能已读档或状态尚未写完")
    fiscal = []
    opening = None
    previous = None
    for row in data(logs / "fiscal.jsonl", state, stream="fiscal", damaged=damaged):
        if row.get("label") != label or not row.get("date"):
            continue
        date = Date.parse(row["date"])
        if (previous and previous > start and date < previous and date < upper
                and not log_join(state, previous, date)):
            raise ValueError(f"{label} 财政记录回退至 {date}，无法区分读档前后的样本")
        previous = date
        if not start <= date <= upper:
            continue
        if date == start and row.get("cadence") == "monthly" and opening is None:
            opening = row  # Also useful before the first completed month.
        if row.get("cadence") == "monthly" and date.months_since(upper) == 0:
            continue
        if date > start and row.get("cadence") == "final" and log_join(state, date, start):
            continue
        if date == start and row.get("cadence") == "final" and not fiscal:
            continue
        if date == upper and (row.get("cadence") != "final" or (fiscal and fiscal[-1]["date"] == str(upper))):
            continue
        fiscal.append(row)
    if not opening:
        opening = snapshot(folder, start) or {"date": str(start)}
    if missing_metrics:
        # Old records can contain just the two clock dates. A same-date
        # final observation can fill the gap, but never use the next decision.
        finals = {m["date"]: m for m in fiscal if m.get("cadence") == "final"}
        for n, row in enumerate(endpoints):
            if row["date"] in missing_metrics and len(row) == 1:
                fallback = finals.get(row["date"]) or snapshot(folder, Date.parse(row["date"]))
                if fallback and any(fallback.get(k) is not None for k in METRICS[1:]):
                    endpoints[n] = fallback
                    missing_metrics.remove(row["date"])
    end = endpoints[-1] if endpoints else opening
    summary = summarize(opening, end, fiscal, label=label, seconds=sum(r.get("seconds", 0) for r in runs),
                        actions=[r.get("actions") or {} for r in runs])
    summary.update(requested_months=months, attempts=len(runs), completed_months=completed,
                   window_complete=not (gaps or damaged["months"] or missing_metrics)
                   and completed == summary["months"] == months if months else None,
                   damaged_lines=dict(damaged), missing_endpoint_metrics=missing_metrics,
                   missing_monthly_samples=max(0, summary["months"] - summary["monthly_records"]),
                   discontinuities=gaps, same_month_resumptions=resumed,
                   unclassified_attempts=sum(not r.get("stopped") for r in runs))
    summary["interruptions"] = [r["stopped"] for r in runs if r.get("stopped") and not r["stopped"].startswith("已走满")]

    def in_scope(value):
        date = Date.parse(value)
        return start <= date < upper or date == upper and (not months or upper.months_since(start) < months)

    summary["sessions"] = [run for run in state.get("runs", []) if in_scope(run["start"])]
    summary["restores"] = [{k: restore[k] for k in ("save", "game_date", "live_date", "from_date",
                                                    "months", "fiscal", "legacy_evidence") if k in restore}
                           for restore in state.get("restores", []) if start <= Date.parse(restore["game_date"]) <= upper]
    summary["reconciled"] = [r for r in state.get("reconciled", []) if in_scope(r["date"])]
    summary["timeline"] = _timeline(state, summary, runs, fiscal)
    summary["construction_history"] = construction_history(folder, start, end, fiscal, opening=opening, endpoints=endpoints)
    summary["expansion"] = expansion_audit(fiscal, runs)
    summary["events"] = [dict(month=r["start"], text=line.strip()) for r in runs for line in r.get("log", []) if "✓ 事件 " in line]
    summary["verified_saves"] = [cp["save"] for cp in state.get("checkpoints", [])
                                 if start <= Date.parse(cp["game_date"]) <= upper and cp["save"] != "autosave"]
    if opium:
        summary["opium"] = opium_audit(opening, end, fiscal, runs, tag=state.get("tag") or "CHI",
                                        continuous=not gaps and not damaged)
    return summary


def historical(path, *, opium=False):
    old = load_json(path)
    start, end, fiscal = old["start_metrics"], old["end_metrics"], old["fiscal_history"]
    summary = summarize(start, end, fiscal, label=Path(path).stem, seconds=old["seconds"], actions=[old["action_outcomes"]])
    if opium:
        run = dict(start=start["date"], receipts=old.get("action_log", []), log=old.get("log_tail", []))
        summary["opium"] = opium_audit(start, end, fiscal, [run], continuous=False)
    return summary


def print_opium(reports):
    def number(value, divisor=1):
        return "-" if value is None else f"{value / divisor:.2f}"

    print("战役", "截止", "逐月推进/目标", "GDP(百万)", "国库(万)", "周收入(万)", "扣投资报销(万)",
          "建造力", "实际施工", "月初实际均值", "生活水平", "统一度", "危机结局", sep="\t")
    for r in reports:
        end, audit = r["end"], r["opium"]
        print(r["label"], end["date"], f"{r.get('completed_months', '-')}/{r.get('requested_months') or '-'}",
              number(end["gdp"], 1e6), number(end["money"], 1e4), number(audit["weekly_income"], 1e4),
              number(audit["income_excluding_investment"], 1e4), number(end["construction"]),
              number(end["construction_used"]), number(audit["avg_construction_used"]),
              number(end["sol"]), number(end["fragile_unity"]), OPIUM_RESULTS[audit["outcome"]], sep="\t")
    for r in reports:
        audit = r["opium"]
        war, progress = audit["war"], audit["ban_progress"]
        seen = war["observed_months"]
        counts = f"交战 {war['war_months']}，其中对英 {war['british_months']}" if seen else "战争情况未知"
        offers = f"有 {len(war['white_offers'])} 个观测日见白和提议。" if war["white_offers"] else ""
        print(f"{r['label']}  月初战争观测 {seen}/{r['months']}，{counts}。{WAR_LOSSES[war['loss_status']]}。{offers}")
        activity = {"ban": "执行禁烟", "unban": "执行解禁", "peace_accept": "接受和约"}
        for action in audit["actions"]:
            stamp = action["date"] if action["source"] == "receipt" else action["date"].rsplit(".", 1)[0] + " 月记录"
            print(f"  {stamp}  {activity.get(action['code'], action['code'])}")
        if progress:
            value, target, days = (progress[k] if progress[k] is not None else "?"
                                   for k in ("value", "target", "timeout_days"))
            print(f"  禁烟进度 {value}/{target}，观测于 {progress['date']}，剩余 {days} 天")
        else:
            print("  禁烟进度未记录")
        for item in war["loss_evidence"]:
            print(f"  {item['date']}  {item['name']}  {item.get('holder') or ''}")
        for item in war["shared_regions"]:
            kind = {True: "条约港", False: "普通分州"}.get(item.get("is_port"), "性质待核实")
            print(f"  {item['date']}  {item.get('owner')}  {item.get('name')}  {kind}  州区 {item.get('region')}")
        for warning in audit["warnings"]:
            print(f"  {warning}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("labels", nargs="*")
    ap.add_argument("--months", type=int)
    ap.add_argument("--from-year", type=int, help="从指定年份 1 月起比较相同起点的分支")
    ap.add_argument("--construction", action="store_true", help="显示年度建造力、施工分配、部门等级和投资池")
    ap.add_argument("--opium", action="store_true", help="核对鸦片危机、战争、禁烟进度与战时损失")
    ap.add_argument("--control", type=Path, help="旧 MCP play 结果 JSON")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    reports = [historical(args.control, opium=args.opium)] if args.control else []
    try:
        reports += [report(label, args.months, from_year=args.from_year, opium=args.opium)
                    for label in (args.labels or [latest()])]
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False))
        return
    for item in reports:
        for restore in item.get("restores", []):
            dates = f"{restore['from_date']} → {restore['game_date']}"
            if restore["live_date"] != restore["game_date"]:
                dates += f"（该年原暂停日 {restore['live_date']}）"
            print(f"{item['label']}  磁盘恢复 {restore['save']}  {dates}，按有效分支统计。")
            if evidence := restore.get("legacy_evidence"):
                print(f"  旧版恢复由 worker.log 第 {evidence['worker_line']} 行和前后年度断点交叉核对。"
                      f"原日志保留，统计排除 {evidence['excluded_months']} 个被替代月份、"
                      f"{evidence['excluded_attempts'] - evidence['excluded_months']} 次中断、"
                      f"{sum(evidence['excluded_fiscal'].values())} 条财政记录。")
                print(f"  同日重载前后 GDP {evidence['checkpoint_gdp']:,.2f} → {evidence['reloaded_gdp']:,.2f}。")
        if trace := item.get("timeline"):
            print(f"{item['label']}  活动分支月末与财政读数吻合 {trace['matched_endpoints']}/{item['months']}，"
                  f"月初样本 {item['monthly_records']}，恢复补记月末 {len(trace['recovered_endpoints'])}，"
                  f"即时读回 {trace['inline_readbacks']}，初始未知 {trace['receipt_totals'].get('unknown', 0)}，"
                  f"未核实 {trace['unresolved_count']}。")
            for action in trace["initially_unknown"]:
                print(f"  {action['date']}  {action['id']}  初始 unknown，后续核验 {action['readback'] or '无记录'}")
            if trace["final_save_warning"]:
                print(f"  {trace['final_save_warning']}")
        if issue := item.get("damaged_lines"):
            print(f"{item['label']}  已跳过损坏行 {issue}，部分记录可能不全。")
        if missing := item.get("missing_endpoint_metrics"):
            print(f"{item['label']}  缺少 {len(missing)} 条月末指标，最早缺失于 {missing[0]}。")
    if args.opium:
        print_opium(reports)
        if not args.construction:
            return
    if args.construction:
        print("战役", "日期", "建造力", "增加", "实际", "政府", "私人", "部门等级", "国库(万)", "投资池(万)", sep="\t")
        for r in reports:
            for m in r.get("construction_history", []):
                amounts = [m.get(k) for k in ("capacity", "growth", "used", "government", "private", "sectors")]
                amounts.extend(m[k] / 10000 if m[k] is not None else None for k in ("money", "pool"))
                print(r["label"], m["date"], *(round(v, 2) if v is not None else "-" for v in amounts), sep="\t")
            if audit := r.get("expansion"):
                share = "-" if audit["private_share"] is None else f"{audit['private_share']:.1%}"
                use = "-" if audit["point_utilization"] is None else f"{audit['point_utilization']:.1%}"
                paid = "-" if audit["mean_used"] is None else f"{audit['mean_used']:.1f}"
                print(f"{r['label']}  月初平均实用 {paid} 点，按点数利用率 {use}，私人承担 {share}，"
                      f"高积压且扩建停滞 {audit['backlog_months']}/{audit['measured_windows']} 个可核对月份，"
                      f"最长连续 {audit['longest_backlog_months']} 个月。")
                print(f"  建造部门执行回执 {audit['sector_receipts']}，最近一次 {audit['last_sector_change'] or '未记录'}，"
                      f"有扩容评估 {audit['decision_samples']} 份，候选受阻 {audit['rejected_candidates']}。")
            if "attempts" in r:
                print(f"{r['label']}  逐月推进 {r['completed_months']} 个月，目标 {r['requested_months'] or '未指定'}，"
                      f"月初样本 {r['monthly_records']}，重复采样 {r['repeated_observations']}，"
                      f"公私施工核对 {r['construction_samples']} 月，偏差 {len(r['allocation_discrepancies'])} 月，"
                      f"中断记录 {len(r['interruptions'])}，同月接续 {len(r['same_month_resumptions'])}，"
                      f"续跑启动 {sum(s.get('mode') == 'resume' for s in r['sessions'])}，"
                      f"核对 {len(r['reconciled'])}，日期断点 {len(r['discontinuities'])}，"
                      f"停止原因缺失 {r['unclassified_attempts']}")
        return
    print("指标", *[r["label"] for r in reports], sep="\t")
    for k in METRICS:
        print(k, *[r["end"][k] for r in reports], sep="\t")
    for k in ("months", "requested_months", "completed_months", "window_complete", "monthly_records",
              "repeated_observations", "same_month_resumptions", "seconds", "changed_laws", "avg_utilization_excluding_opening",
              "fiscal_records", "negative_credit", "defaults", "lowest_sol", "discontinuities", "interruptions"):
        print(k, *[r.get(k, "-") for r in reports], sep="\t")
    for good, limit in PRESSURE.items():
        print(f"{good} 买/卖 > {limit}", *[r["pressure"][good]["above"] for r in reports], sep="\t")


if __name__ == "__main__":
    main()
