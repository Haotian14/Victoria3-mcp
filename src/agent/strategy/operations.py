"""Non-economic policies. Targets use names and stable keys, never cached UI offsets."""
from agent.strategy import budget, config, defense, diplomacy, growth, qing
from agent.strategy.config import Decision
from agent.strategy.facts import amount, Treasury


def journal(world):
    if world.country.get("tag") == "CHI":
        yield from qing.journal(world)


def foreign(world, offset):
    country = config.profile(world)
    spec = country.get("diplomacy", {})
    proactive = spec.get("proactive", {})
    for p in world.proposals:
        if p.get("kind") == "sway" and p.get("can_decline") is False:
            continue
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
                    score = diplomacy.frontier_priority(world, tag, act)
                    if score is not None:
                        yield Decision("diplomacy", args, "预防边疆冲突，改善关系" if score else "改善关系", 1 + score)
                    continue
                if tag in country.get("defense", {}).get("frontier_subjects", ()):
                    continue  # No gifts, agreements or changes of status for a subject.
                # An embassy must be offered by the great power to us. A
                # localized action name cannot establish that direction.
                for key in ("trade_privilege", "gift"):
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
    causes = country.get("movements", {})
    laws = {law.key for law in world.laws.values()}
    for m in world.movements:
        name = m["name"]
        if name not in causes.get("bolster", ()) or m["suppressed"]:
            continue
        targets = causes.get("while_laws", {}).get(name)
        if targets and not laws:
            continue
        useful = not targets or not laws.isdisjoint(targets)
        if useful != m["bolstered"]:
            yield Decision("movement", dict(name=name, on=useful),
                           "为尚未完成的改革争取支持" if useful else "目标已完成，收回运动占用的权威",
                           5 if useful else 80)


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


def military_pay(world, facts, war, tension, spec):
    # Low halves the training rate. Avoid entering a known border crisis
    # on low pay when the recurring budget already supports the next band.
    baseline = "Medium" if war else "Low"
    current = world.wages.get("Military")
    border_war = any(defense.frontier(w, spec, world.country.get("tag")) for w in world.wars)
    if not border_war and (war or not tension):
        return baseline
    target = "High" if border_war else "Medium"
    if current not in ("Low", "Medium", "High") or (border_war and current == "Low"):
        return baseline
    treasury = Treasury.read(world.country)
    wages = world.country.get("military_wages")
    pending = getattr(facts, "pending_weekly", None)
    if not amount(pending) or not amount(wages) or wages <= 0 or treasury.emergency:
        return baseline
    quote = max(0, pending) + (0 if current == target else wages * .25)
    if treasury.balance >= quote and treasury.covers(quote):
        return target
    return baseline


def military(world, facts=None):
    if world.wars is None:
        return
    war = bool(world.wars or world.threatened)
    spec = defense.config(world)
    tension = any(amount(world.partner_relations.get(k)) and
                  world.partner_relations[k] < spec["frontier_threat_relations"]
                  for k in diplomacy.frontier_partners(world))
    if world.plays is not None:
        yield from defense.staff(world, facts, war)
    government = "Low" if budget.emergency(world) else budget.government_wage_level(world, war)
    pay = military_pay(world, facts, war, tension, spec)
    for which, level in (("Military", pay), ("Government", government)):
        if world.wages.get(which) != level:
            why = "战时军饷" if war else "边疆紧张，恢复训练速度" if tension and level == "Medium" else "军饷调整"
            yield Decision("set_wage", dict(which=which, level=level), why if which == "Military" else "政府工资调整")
    targets = config.profile(world).get("military_targets")
    if war or not targets or not world.army:
        return
    rows = world.army
    regular = sum(r["regular"] for r in rows)
    expected = sum(r["expected_regular"] + r["expected_conscripts"] for r in rows)
    if not regular <= int(world.country["army_size"]) <= expected:
        return  # 队伍改编过渡期不可裁军，仍需维持其他领域的决策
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
            # A thin investment pool can shift more than half the construction
            # bill onto government for one week. Reduce the queue first. Only
            # a deficit outside that bill justifies routine peacetime layoffs.
            funding = facts.funding if facts else None
            if funding:
                other_deficit = deficit - growth.net_bill(world.country) + facts.pending_weekly
                if other_deficit > 0 and funding.public_flow < 0 and deficit > funding.draw:
                    cuts = 2
            else:
                cuts = 2
    floor = spec.get("frontier_regular_floor", 0)
    if budget.emergency(world):
        floor = 0
    elif tension:
        cuts = 0
    # Shed the oldest equipment first and preserve a national minimum
    # even if the individual infantry/cavalry targets are both met.
    tech = {name: level for level, unit in enumerate(spec["infantry"]) for name in unit["names"]}
    for row in sorted(reversed(rows), key=lambda r: tech.get(r["type"], 99)):
        if not cuts:
            break
        for group, field in ((row["group"], "expected_regular"), ("conscripts", "expected_conscripts")):
            if group not in totals or group not in targets:
                continue
            over = min(cuts, row[field], totals[group] - targets[group])
            if field == "expected_regular":
                over = min(over, max(0, regular - floor))
            for n in range(over):
                args = dict(name=row["name"], group=row["group"], type=row["type"],
                            regular=field == "expected_regular", expected=row[field] - n)
                yield Decision("disband", args, "和平期财政承压，逐步裁减超编")
                totals[group] -= 1
                if field == "expected_regular":
                    regular -= 1
                cuts -= 1
    if deficit >= 0 or budget.emergency(world):
        return
    name = rows[0]["name"]
    missing = targets.get("conscripts", 0) - totals["conscripts"]
    if missing > 0:
        yield Decision("conscripts", dict(name=name, count=min(10, missing)), "增加预备征召营")
    if (regular_recruitment_allowed(world, False) and "artillery" in world.researched
            and defense.arms_available(world.prices, {"artillery": 1}, defense.config(world)["arms_ratio"])):
        quota = config.profile(world).get("military_recruitment", {}).get("max_per_month", 2)
        needed = min(quota, targets.get("artillery", 0) - totals["artillery"])
        for s in world.states:
            for key in ("building_barrack", "building_barracks"):
                if needed > 0 and key in s.buildings and s.buildings[key].levels > 0:
                    yield Decision("recruit", dict(name=name, state=s.id, building=key), "补充常备营")
                    needed -= 1
