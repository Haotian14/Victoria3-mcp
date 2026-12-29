"""Read-only run telemetry."""
from typing import Any
from collections import Counter
from agent import observe
from agent.memory import Memory


METRICS = ("gdp", "money", "balance", "income", "expenses", "construction", "construction_used",
           "sol", "literacy", "population", "prestige", "max_companies", "num_companies",
           "credit_max", "credit_left", "in_default", "bankrupt", "interest", "military",
           "military_wages", "military_goods", "subsidies", "construction_goods",
           "government_construction_goods", "government_wages", "government_goods",
           "institutions", "army_size", "construction_paused", "trade_subventions", "rank", "rank_name",
           "loan_penalty", "opium_conceded", "opium_penalty", "opium_target", "lost_opium_wars", "influence", "conflict",
           "fragile_unity", "government_construction_used",
           "private_construction_used", "legitimacy", "queue_government", "queue_private", "tax_waste", "authority",
           "authority_base", "authority_mult", "authority_income",
           "bureaucracy", "bureaucracy_income", "institution_level_cost", "government_dividends", "investment_income",
           "investment_pool", "investment_pool_change", "private_allocation",
           "innovation", "innovation_cap", "radicals", "loyalists", "research_status")


def expansion_review(plan):
    """Separate candidate generation, ledger admission and game receipts."""
    def sector(action):
        return (action.kind in ("build", "set_pm")
                and action.args.get("building") == "building_construction_sector")

    approved = [action for action in plan.approved if sector(action)]
    failures = [r for r in plan.rejected if sector(r.candidate)]
    counts = Counter((r.candidate.kind, r.code) for r in failures)
    return dict(approved=[a.key for a in approved],
                rejected={f"{kind}/{code}": n for (kind, code), n in counts.items()},
                first_reason=failures[0].reason if failures else None)


def metrics(snap: observe.Snapshot) -> dict[str, Any]:
    out: dict[str, Any] = {"date": str(snap.date)}
    out.update({k: snap.country.get(k) for k in METRICS})
    gdp, pop = out.get("gdp"), out.get("population")
    if gdp and pop:
        out["gdp_per_capita"] = gdp / pop   # 人均 GDP：GDP 增长可能只是人口/建造堆出来的
    if out["construction"] and out["construction_used"] is not None:
        out["construction_utilization"] = out["construction_used"] / out["construction"]
    if pop and out["radicals"] is not None:
        out["radical_share"] = out["radicals"] / pop
    out["laws"] = sum(1 for law in snap.laws.values() if law.key)
    igs = {ig.name: ig for ig in snap.igs}
    ind = igs.get("实业家")
    out["industrialists_clout"] = ind.clout if ind else None
    out["government"] = ",".join(ig.name for ig in snap.igs if ig.in_gov)
    out["tax_level"], out["researching"] = snap.tax_level, snap.researching
    out['law_enactment'] = snap.country.get('law_enactment')
    if snap.laws:
        out["law_keys"] = {g: law.key for g, law in snap.laws.items()}
    if snap.states and any(s.buildings for s in snap.states):
        levels: dict[str, int] = {}
        for state in snap.states:
            for key, row in state.buildings.items():
                if row.levels:
                    levels[key] = levels.get(key, 0) + row.levels
        out["building_levels"] = levels
        out["construction_methods"] = {}
        for s in snap.states:
            row = s.buildings.get("building_construction_sector")
            if row and row.levels and row.current_pms:
                method = row.current_pms[0]
                out["construction_methods"][method] = out["construction_methods"].get(method, 0) + row.levels
        out["goods"] = snap.prices
    if isinstance(snap, observe.WorldSnapshot):
        if snap.private_queue is not None:
            active = [q for q in snap.private_queue if q.get("under_construction") is True]
            complete = (len(snap.private_queue) == snap.country.get("queue_private")
                        and all(q.get("under_construction") is not None for q in snap.private_queue)
                        and all(q.get("points") is not None for q in active))
            out["private_projects"] = dict(total=len(snap.private_queue), active=len(active),
                                           complete=complete, points=sum(q["points"] for q in active) if complete else None)
        out["wars"] = snap.wars
        out["rankings"] = {k: snap.country.get(k) for k in ("gdp_ranking", "gdp_per_capita_ranking", "sol_ranking")}
        out["partner_relations"] = snap.partner_relations
        out["embassies_received"] = snap.embassy_count
        out["embassy_requests"] = snap.embassy_requests
        out["amendments"] = snap.amendments
        out["plays"] = snap.plays
        out["invasions"] = snap.invasions
        out["mobilized"] = sum(row.get("regular") or 0 for row in snap.formations if row.get("mobilized"))
        out["movements"] = [dict(name=m.get("name"), boosted=m.get("bolstered"),
                                 radicalism=m.get("radicalism")) for m in snap.movements]
        out["journal"] = {e["key"]: e["bars"] for e in snap.journal.get("journal_entries", ())
                          if e.get("bars")}
        out["journal_progress"] = {e["key"]: {k: e.get(k) for k in ("progress_value", "goal_total", "timeout_days")}
                                   for e in snap.journal.get("journal_entries", ())
                                   if e.get("has_progress") or e.get("timeout_days") not in (None, "0")}
        out["military_upgrades"] = [dict(name=r.get("name"), unit=r.get("type"), count=r.get("regular"))
                                    for r in snap.army if r.get("upgrading")]
        out["famine_states"] = [s.name for s in snap.states if s.famine]
        out["technologies"] = sorted(snap.researched)
        out["tax_waste"], _ = observe.tax_waste_ratio(snap.country.get("tax_waste_amount"), snap.states)
        if out["military_wages"] is not None and out["military_goods"] is not None:
            out["military"] = out["military_wages"] + out["military_goods"]
    return observe.plain_data(out)


def _je_detail(e: dict[str, Any], snap: observe.Snapshot | None = None) -> str:
    parts: list[str] = []
    if e.get("has_progress"):
        pct = str(e.get("progress_percent") or "")
        try:
            pct = f"{float(pct):.0%}"
        except ValueError:
            pass
        parts.append(f"进度 {e.get('progress_value')}/{e.get('goal_total')}（{pct}）")
    for bar in e.get("bars") or []:
        if bar.get("name"):
            parts.append(f"{bar['name']} {bar.get('value', '')}/{bar.get('max', '')}")
    days = str(e.get("timeout_days") or "")
    if days and days != "0":
        parts.append(f"剩余 {days} 天")
    if e.get("can_complete"):
        parts.append("可完成")
    if e.get("progressing"):
        parts.append("进行中")
    if e["key"] == "je_set_up_paper_import":
        parts.append("需要 paper 进口补贴且价格 ≤1.2×基准")
    elif e["key"] == "je_urbanization_events_2":
        parts.append("农本主义会使其失效")
    elif e["key"] == "je_earn_recognition":
        parts.append("获认可有助于巩固统一")
        if snap is not None:
            econ = snap.laws.get("lawgroup_economic_system")
            if econ and econ.key == "law_traditionalism":
                parts.append("传统主义 −1/月")
            literacy = snap.country.get("literacy") or 0.0
            if literacy < 0.4:
                parts.append(f"识字率 {literacy:.0%} <40%")
    buttons = [x["name"] for x in e.get("buttons", []) if x.get("possible")]
    if buttons:
        parts.append(f"可点按钮 {buttons}")
    return "；".join(parts)


def _situation_alerts(snap: observe.Snapshot, mem: Memory) -> tuple[str, ...]:
    """“当前形势”的推导版：游戏面板 TopFrontend.AccessImportantActions 是界面对象，
    桥接层读不到；这里用同一批状态（缺货/过剩/合法性/赤字/SoL/研究/公司槽/饥荒/并入/法律停滞）
    生成一份可操作的摘要。"""
    scored: list[tuple[float, str]] = []
    for g in observe.TRADE_WATCH_GOODS:
        p = snap.prices.get(g) or {}
        buy, sell = float(p.get("buy") or 0.0), float(p.get("sell") or 0.0)
        if not buy and not sell:
            continue
        ratio = buy / max(sell, 1.0)
        price, base = float(p.get("price") or 0.0), float(p.get("base") or 0.0)
        px = price / base if base else 0.0
        if ratio >= 1.5 or (px and px >= 1.3):
            scored.append((ratio + px, f"缺货 {g} {ratio:.1f}/{px:.2f}"))
        elif px and px <= 0.7:
            scored.append((1.0 / px, f"过剩 {g} {px:.2f}"))
    scored.sort(reverse=True)
    alerts = [x[1] for x in scored[:4]]
    leg = snap.country.get("legitimacy") or 0.0
    if leg and leg < 50:
        alerts.append(f"合法性 {leg:.0f}")
    balance = snap.country.get("balance") or 0.0
    money = snap.country.get("money") or 0.0
    if balance < 0 and money < -balance * 30:
        alerts.append(f"赤字 {balance:,.0f}/周")
    sol = snap.country.get("sol") or 0.0
    if sol and sol < 7:
        alerts.append(f"SoL {sol:.2f}")
    if not snap.researching:
        alerts.append("无研究")
    maxc = int(snap.country.get("max_companies") or 0)
    numc = int(snap.country.get("num_companies") or 0)
    if maxc > numc and snap.companies and snap.companies.available:
        alerts.append("公司槽空位")
    famine = sum(1 for s in snap.states if s.famine)
    if famine:
        alerts.append(f"饥荒州 {famine}")
    uninc = sum(1 for s in snap.states if not s.incorporated)
    if uninc:
        alerts.append(f"未并入州 {uninc}")
    if mem.law_stall >= 12:
        alerts.append(f"法律停滞 {mem.law_stall} 月")
    return tuple(alerts)
