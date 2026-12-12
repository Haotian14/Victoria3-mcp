"""Non-economic policies. Targets use names and stable keys, never cached UI offsets."""
from agent.strategy import budget, config, diplomacy
from agent.strategy.config import Decision


def journal(world):
    if False:
        yield None


def foreign(world, offset):
    country = config.profile(world)
    spec = country.get("diplomacy", {})
    proactive = spec.get("proactive", {})
    for p in world.proposals:
        yield Decision("proposal", dict(actor=p.get("actor"), name=p.get("name"), kind=p.get("kind"),
                                        accept=diplomacy.accept_proposal(p, world)), "回复外交提议")
    targets = diplomacy.improve_targets(world)
    start = offset % len(targets) if targets else 0
    for tag in targets[start:] + targets[:start] + spec.get("tributary_targets", []):
        for act in world.diplomacy.get(tag, ()):
            if not act.get("valid") or act.get("active"):
                continue
            args = dict(country=tag, action=act["action"])
            if tag in spec.get("tributary_targets", ()) and diplomacy.match_action(act, spec.get("tributary_keywords")):
                yield Decision("subject", args, "朝贡或保护关系")
            elif tag in targets:
                if act["action"] in ("increase_relations", "improve_relations"):
                    yield Decision("diplomacy", args, "改善关系", 1)
                for key in ("trade_privilege", "embassy", "gift"):
                    if key == "embassy" and "je_earn_recognition" not in (world.journal_keys or ()):
                        continue
                    if diplomacy.match_action(act, proactive.get(key)):
                        if key == "gift":
                            args["cash"] = proactive.get("gift_budget", 5000)
                        yield Decision("diplomacy", args, key, 0 if key == "gift" else 2)
                        break
    if world.bloc.get("in_bloc"):
        for kw in country.get("power_bloc", {}).get("principle_priority", ()):
            for name in world.bloc.get("principles", ()):
                if kw in name:
                    yield Decision("bloc", dict(name=name), "升级集团原则")
    for m in world.movements:
        if (m["name"] in country.get("movements", {}).get("bolster", ())
                and not m["bolstered"] and not m["suppressed"]):
            yield Decision("movement", dict(name=m["name"]), "扶持政治运动")


def regular_recruitment_allowed(snap, at_war):
    spec = config.profile(snap).get("military_recruitment", {})
    if budget.emergency(snap) or (snap.country.get("balance") or 0) <= 0:
        return False
    if at_war:
        return True
    if spec.get("peace_requires_recognized"):
        rank = snap.country.get("rank_name") or ""
        if not rank or "未受认可" in rank or "unrecognized" in rank.lower():
            return False
    return (snap.country.get("bureaucracy") or 0) >= 0


def military(world):
    if world.wars is None:
        return
    war = bool(world.wars)
    government = "Low" if budget.emergency(world) else budget.government_wage_level(world, war)
    for which, level in (("Military", "Medium" if war else "Low"), ("Government", government)):
        if world.wages.get(which) != level:
            yield Decision("set_wage", dict(which=which, level=level), "战时军饷" if war else "工资调整")
    targets = config.profile(world).get("military_targets")
    if war or not targets or not world.army:
        return
    rows = world.army
    regular = sum(r["regular"] for r in rows)
    expected = sum(r["expected_regular"] + r["expected_conscripts"] for r in rows)
    if not regular <= int(world.country["army_size"]) <= expected:
        raise ValueError("编队数量与国家营数不一致")
    totals = {g: sum(r["expected_regular"] for r in rows if r["group"] == g)
              for g in ("infantry", "artillery", "cavalry")}
    totals["conscripts"] = sum(r["expected_conscripts"] for r in rows)
    # One shared monthly limit across formations. A small, affordable deficit
    # is no reason to dismiss workers either.
    deficit = -(world.country.get("balance") or 0)
    cuts = 0
    if deficit > 0:
        if budget.emergency(world):
            cuts = 5
        elif deficit > .05 * (world.country.get("expenses") or 0):
            cuts = 2
    for row in reversed(rows):
        if not cuts:
            break
        for group, field in ((row["group"], "expected_regular"), ("conscripts", "expected_conscripts")):
            if group not in totals or group not in targets:
                continue
            over = min(cuts, row[field], totals[group] - targets[group])
            for n in range(over):
                args = dict(name=row["name"], group=row["group"], type=row["type"],
                            regular=field == "expected_regular", expected=row[field] - n)
                yield Decision("disband", args, "和平期财政承压，逐步裁减超编")
                totals[group] -= 1
                cuts -= 1
    if deficit >= 0 or budget.emergency(world):
        return
    name = rows[0]["name"]
    missing = targets.get("conscripts", 0) - totals["conscripts"]
    if missing > 0:
        yield Decision("conscripts", dict(name=name, count=min(10, missing)), "增加预备征召营")
    if regular_recruitment_allowed(world, False):
        quota = config.profile(world).get("military_recruitment", {}).get("max_per_month", 2)
        needed = min(quota, targets.get("artillery", 0) - totals["artillery"])
        for s in world.states:
            for key in ("building_barrack", "building_barracks"):
                if needed > 0 and key in s.buildings and s.buildings[key].levels > 0:
                    yield Decision("recruit", dict(name=name, state=s.id, building=key), "补充常备营")
                    needed -= 1
