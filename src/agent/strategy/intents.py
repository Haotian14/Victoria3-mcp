"""Translate policy decisions into dated, resource-priced intents."""
from dataclasses import replace
from agent.observe import TAX_LEVELS
from agent.strategy.config import profile
from agent.strategy import construction, decrees, institutions, project_costs, subsidies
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
            if ((x["building"] == construction.SECTOR and w.country.get("construction_goods")) or
                    (x["building"] in (construction.ADMIN, construction.UNIVERSITY) and row.employment == 1)):
                from agent.strategy.materials import current_method
                current = current_method(gd, row, x["pm"])
                if current:
                    weekly = max(0, weekly - bill(current))
                    source = "同组生产方式全栋材料差额"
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
    elif k in ("set_decree", "remove_decree"):
        cost = Cost(authority=decrees.authority_cost(w, x["decree"]) if k == "set_decree" else 0)
        conflicts = (*conflicts, f"decree:{x['state']}:{x['decree']}")
    elif k == "toggle_consumption_tax":
        tax = profile(w).get("consumption_tax") or {}
        authority = tax.get("authority_costs", {}).get(x["goods"], tax.get("cost_per_good", 100))
        cost = (Cost(authority=authority) if x["on"]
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
        cost = Cost(authority=profile(w).get("movements", {}).get("authority", 200) if x.get("on", True) else 0)
    elif k == "set_wage":
        old = w.wages.get(x["which"])
        if not old or TAX_LEVELS.index(old) < TAX_LEVELS.index(x["level"]):
            steps = TAX_LEVELS.index(x["level"]) - (TAX_LEVELS.index(old) if old else 0)
            cost = Cost(weekly=.25 * max(1, steps) * (w.country.get(x["which"].lower() + "_wages") or 0))
    elif k in ("mobilize", "raise_conscripts", "upgrade_army"):
        cost = Cost(weekly=x["weekly"])
        key = f"{k}:{x['name']}"
        conflicts = ("formation:" + x["name"],)
    elif k == "white_peace":
        conflicts = ("war:" + x["war"],)
    elif k == "defend_invasion":
        conflicts = ("war:" + x["war"], "formation:" + x["name"])
    elif k == "commander_order":
        conflicts = ("commander:" + x["name"],)
    elif k == "recruit_commander":
        key = "recruit_commander:" + x["formation"]
        conflicts = ("recruit_commander", "commander:" + x["name"], "formation:" + x["formation"])
        cost = Cost(bureaucracy=x["bureaucracy"])
    elif k == "recruit":
        cost = Cost(weekly=1000, points=w.costs.get(x["building"]) or gd.buildings[x["building"]].get("construction"))
        if w.country.get("construction_paused"):
            requires = ("resume",)
    elif k == "conscripts":
        cost = Cost(weekly=1000)
    elif k == "diplomacy":
        cost = Cost(cash=x.get("cash", 0))
    if k in ("build", "set_pm") and x["building"] == construction.ADMIN and "weekly_reservation" in x:
        from agent.strategy.facts import amount
        quote = x["weekly_reservation"]
        if not amount(quote) or quote < 0 or not amount(cost.weekly):
            blocked = blocked or "行政周成本不可核验"
        elif quote > cost.weekly:
            cost = replace(cost, weekly=quote)
            source = "行政含工资及现有纸张采购涨价预留"
        if x.get("reservation_source") == "reform":
            conflicts = (*conflicts, "reform_paper")
    if (k in ("build", "set_pm") and x["building"] != construction.SECTOR
            and profile(w).get("industrialization")):
        # A whole-state method quote includes the observed queue, not levels
        # about to be ordered in this batch. Reprice the other action next month.
        # Construction sectors have their own multi-level accounting in Ledger.
        conflicts = (*conflicts, f"capacity:{x['state']}:{x['building']}")
    return Candidate(key, category, d, priority, str(w.date), cost, conflicts, requires,
                     ("same_date", "target_valid", *checks), blocked, source)
