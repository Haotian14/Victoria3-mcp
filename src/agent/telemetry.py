"""Read-only run telemetry."""
from typing import Any
from agent import observe
from agent.memory import Memory


METRICS = ("gdp", "money", "balance", "income", "expenses", "construction", "construction_used",
           "sol", "literacy", "population", "prestige", "max_companies", "num_companies",
           "credit_max", "credit_left", "in_default", "bankrupt", "interest", "military",
           "military_wages", "military_goods", "subsidies", "construction_goods",
           "government_construction_goods", "government_wages", "government_goods",
           "institutions", "army_size", "construction_paused", "trade_subventions", "rank", "rank_name",
           "loan_penalty", "opium_conceded", "fragile_unity", "government_construction_used",
           "private_construction_used", "legitimacy", "queue_government", "queue_private", "tax_waste", "authority",
           "bureaucracy", "bureaucracy_income", "institution_level_cost", "government_dividends", "investment_income",
           "innovation", "innovation_cap", "radicals", "loyalists", "research_status")


def metrics(snap: observe.Snapshot) -> dict[str, Any]:
    out: dict[str, Any] = {"date": str(snap.date)}
    out.update({k: snap.country.get(k) for k in METRICS})
    gdp, pop = out.get("gdp"), out.get("population")
    if gdp and pop:
        out["gdp_per_capita"] = gdp / pop   # 人均 GDP：GDP 增长可能只是人口/建造堆出来的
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
        out["goods"] = snap.prices
    if isinstance(snap, observe.WorldSnapshot):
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
        parts.append("承认后脆弱的统一也会完成")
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
