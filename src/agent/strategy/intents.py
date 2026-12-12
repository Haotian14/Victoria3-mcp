"""Translate policy decisions into dated, resource-priced intents."""
from agent.observe import TAX_LEVELS
from agent.strategy.config import profile
from agent.strategy import construction, institutions, project_costs, subsidies
from agent.strategy.allocation import Candidate, Cost


def intent(gd, w, d, category, priority, *, key=None, cost=None, conflicts=(), requires=(),
           blocked="", source="", checks=()):
    k, x = d.kind, d.args
    identity = ":".join(str(x[a]) for a in sorted(x) if a not in
                        ("acceptable", "goal", "weekly_reservation", "reservation_source", "estimated_bureaucracy_cost"))
    key = key or f"{k}:{identity}"
    cost = cost or Cost()
    if k == "build":
        q = project_costs.estimate(gd, w, d, w.researched, w.costs)
        cost = Cost(weekly=q.operating_weekly, points=q.construction_points)
        source = q.source
        key = f"build:{x['state']}:{x['building']}"
        if w.country.get("construction_paused"):
            requires = ("resume",)
    elif k == "set_pm":
        key = f"pm:{x['state']}:{x['building']}"
        if x["building"] in (construction.SECTOR, construction.UNIVERSITY, construction.ADMIN):
            row = w.state(x["state"]).buildings[x["building"]]
            def bill(pm):
                return row.levels * sum(max(0, q) * (w.prices.get(g, {}).get("price") or gd.goods[g]["cost"])
                                        for g, q in gd.pms[pm]["inputs"].items())
            weekly = bill(x["pm"])
            source = "目标生产方式全栋投入估计"
            if x["building"] == construction.SECTOR and w.country.get("construction_goods"):
                frames = gd.pmgs[gd.buildings[construction.SECTOR]["pmgs"][0]]["pms"]
                current = next((pm for pm in row.current_pms if pm in frames), None)
                if current:
                    weekly = max(0, weekly - bill(current))
                    source = "建造框架全栋材料差额"
            cost = Cost(weekly=weekly)
    elif k == "set_tax":
        steps = TAX_LEVELS.index(w.tax_level) - TAX_LEVELS.index(x["level"])
        cost = Cost(weekly=max(0, steps) * .12 * (w.country.get("income") or 0))
        source = "每档按收入的12%压力预留"
    elif k == "set_institution":
        key = "institution:" + x["institution"]
        row = (w.institution_details or {}).get(x["institution"])
        reducing = row and row.level is not None and x["level"] <= row.level
        cost = Cost(bureaucracy=0 if reducing else institutions.reservation(w, d))
    elif k == "set_decree":
        cost = Cost(authority=100)
    elif k == "toggle_consumption_tax":
        tax = profile(w).get("consumption_tax") or {}
        cost = (Cost(authority=tax.get("cost_per_good", 100)) if x["on"]
                else Cost(weekly=.02 * (w.country.get("income") or 0)))
    elif k == "state_action":
        population = w.state(x["state"]).population
        cost = Cost(bureaucracy=max(1, population / 10000) if population is not None else None)
        source = "按州人口估计"
    elif k == "subsidy":
        key = f"subsidy:{x['state']}:{x['building']}:{x['on']}"
        cost = Cost(weekly=subsidies.weekly_reservation(w, d))
        conflicts = (f"ownership:{x['state']}:{x['building']}",)
    elif k == "privatize":
        conflicts = (f"ownership:{x['state']}:{x['building']}",)
    elif k == "trade_policy":
        key = f"trade:{x['goods']}:{x['side']}"
        if x["policy"].startswith("Subventions"):
            p = w.prices.get(x["goods"], {})
            cost = Cost(weekly=max(1000, .1 * (p.get("price") or 0) * max(p.get("buy") or 0, p.get("sell") or 0)))
            source = "按市场订单金额10%估计"
    elif k == "decision" and x["decision"] == "举办一场大型博览会":
        cost = Cost(cash=w.country.get("expenses"))
        source = "博览会按一周总支出预留"
    elif k == "movement":
        cost = Cost(authority=100)
    elif k == "set_wage":
        old = w.wages.get(x["which"])
        if not old or TAX_LEVELS.index(old) < TAX_LEVELS.index(x["level"]):
            cost = Cost(weekly=.25 * (w.country.get(x["which"].lower() + "_wages") or 0))
    elif k == "recruit":
        cost = Cost(weekly=1000, points=w.costs.get(x["building"]) or gd.buildings[x["building"]].get("construction"))
        if w.country.get("construction_paused"):
            requires = ("resume",)
    elif k == "conscripts":
        cost = Cost(weekly=1000)
    elif k == "diplomacy":
        cost = Cost(cash=x.get("cash", 0))
    return Candidate(key, category, d, priority, str(w.date), cost, conflicts, requires,
                     ("same_date", "target_valid", *checks), blocked, source)
