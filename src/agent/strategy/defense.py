"""Defensive policy using only the game's existing player commands."""
import hashlib
import json
from collections import Counter

from agent.strategy.config import Decision, cfg, profile
from agent.strategy.facts import amount, Treasury


def config(world):
    base = cfg()["defense"]
    combined = {**base, **profile(world).get("defense", {})}
    combined["no_separate_peace"] = tuple(dict.fromkeys(
        [*base["no_separate_peace"], *combined["no_separate_peace"]]))
    if world.country.get("opium_target"):
        # The ban only progresses during peace. A quick, intact settlement
        # is preferable to waiting for our own support to collapse.
        combined["peace_support"] = 100
    if world.country.get("opium_target") or world.country.get("opium_unresolved"):
        combined.pop("loss_control", None)
    return combined


def target(play, tag):
    return (play.get("targeted") is True or
            (play.get("targeted") is None and tag and play.get("target_tag") == tag))


def frontier(war, spec, tag):
    if (war.get("targeted") is not True or internal_war(war, spec)
            or not any(r.get("tag") == tag for r in war.get("defenders", ()))):
        return None
    leaders = [r.get("tag") for r in war.get("attackers", ()) if r.get("negotiator") is True]
    if len(leaders) == 1 and leaders[0] in spec.get("frontier_partners", ()):
        return leaders[0]


def frontier_base(unit, spec):
    return (unit.get("hq") or "").lstrip("\x16") in spec.get("frontier_bases", ())


def strength_needed(world, spec, total):
    targets = [p for p in world.plays or () if target(p, world.country.get("tag"))]
    if not targets and not world.wars:
        return 0
    enemy = sum(max(0, p.get("opponent_mobilized") or 0) for p in targets)
    desired = max(spec["mobilization_floor"], enemy * spec["mobilization_ratio"])
    if world.wars:
        fraction = spec["penalty_fraction"] if world.country.get("opium_penalty") else spec["war_fraction"]
        border = [w for w in world.wars if frontier(w, spec, world.country.get("tag"))]
        if border:
            fraction = max(fraction, spec.get("frontier_war_fraction", fraction))
            # The play can disappear from the play list on the first war day.
            # Do not add its force a second time when both lists still show it.
            standing = sum(w["opponent_mobilized"] for w in border
                           if amount(w.get("opponent_mobilized")) and w["opponent_mobilized"] > 0)
            desired = max(desired, standing * spec["mobilization_ratio"])
        desired = max(desired, total * fraction)
    landings = [i for i in world.invasions if i.get("targeted") is True and i.get("ended") is False]
    if landings:
        attackers = sum(i["attacking_units"] for i in landings
                        if amount(i.get("attacking_units")) and i["attacking_units"] > 0)
        desired = max(desired, .75 * total, spec["landing_ratio"] * attackers)
    return min(total, desired)


def combat_ready(row):
    return row.get("mobilized") is True and row.get("mobilizing") is False


def deployable(row):
    """Never pull a formation off a front, out of a battle or off another mission."""
    return (combat_ready(row) and amount(row.get("regular")) and row["regular"] > 0
            and not any(row.get(field) is True for field in ("traveling", "invasion", "at_front", "in_battle")))


def led(row):
    if row.get("has_commander") is not None:
        return row["has_commander"] is True
    return bool(row.get("general"))


def may_mobilize(row):
    return (row.get("can_mobilize") is True and row.get("mobilized") is False
            and row.get("mobilizing") is False and amount(row.get("regular")) and row["regular"] > 0)


def available_units(world):
    formations = getattr(world, "formations", ()) or ()
    names = Counter(f.get("name") for f in formations)
    return [f for f in formations if f.get("name") and names[f["name"]] == 1
            and f.get("tag") == world.country.get("tag")]


# Vanilla 1.15.3 common/commander_ranks/00_commander_ranks.txt. Never
# infer a rank from offer order, or charge an admiral's fallback title.
GENERAL_COST = {label: cost for cost, titles in (
    (10, ("陆军准将", "Brigadier General")), (15, ("陆军少将", "Major General")),
    (20, ("陆军中将", "Lieutenant General")), (25, ("陆军上将", "General")),
    (30, ("陆军元帅", "Field Marshal"))) for label in titles}


def vacant(unit, tag, spec):
    return (unit.get("tag") == tag and unit.get("name") and unit.get("has_commander") is False
            and not unit.get("general") and amount(unit.get("regular"))
            and unit["regular"] >= spec.get("commander_min_regular", 20)
            and all(unit.get(k) is False for k in ("in_battle", "traveling", "invasion"))
            and unit.get("at_front") is not True
            and (unit.get("mobilized") is False or unit.get("at_front") is False))


def _indexed(rows):
    return all(type(r.get("index")) is int and r["index"] == i and r.get("name")
               and not r["name"].startswith("\x01") for i, r in enumerate(rows))


def recruit_choice(snap, units, roster, offers, danger, pending=0):
    """Recompute from the live lists. The digest can veto stale ordinals but
    is never used to locate a character or a formation."""
    spec = config(snap)
    tag, admin = snap.country.get("tag"), snap.country.get("bureaucracy")
    treasury = Treasury.read(snap.country)
    if (not tag or treasury.emergency or treasury.balance <= 0 or not amount(admin)
            or not amount(pending) or pending < 0 or not offers or roster is None
            or len(roster) >= spec.get("commander_limit", 0)
            or not all(_indexed(rows) for rows in (units, roster, offers))
            or sum(u.get("has_commander") is True for u in units) > len(roster)):
        return None
    names = Counter(r["name"] for rows in (offers, roster) for r in rows)
    armies = Counter(u["name"] for u in units)
    choices = [r for r in offers if names[r["name"]] == 1 and r.get("rank") in GENERAL_COST]
    eligible = [u for u in units if armies[u["name"]] == 1 and vacant(u, tag, spec)]
    if not eligible or not choices:
        return None
    person = min(choices, key=lambda r: (GENERAL_COST[r["rank"]], r["name"]))
    amount_due = GENERAL_COST[person["rank"]]
    reserve = profile(snap).get("institution_bureaucracy_buffer", 500)
    if not danger:
        reserve = max(reserve, spec["commander_peace_buffer"])
    if admin < reserve + pending + amount_due:
        return None
    unit = max(eligible, key=lambda u: (frontier_base(u, spec), u["regular"],
                                        -(u.get("organization") or 0), u["name"]))
    check = (person["index"], person["name"], person["rank"], unit["index"], unit["name"],
             unit["regular"], len(roster), danger)
    args = dict(name=person["name"], rank=person["rank"], formation=unit["name"], bureaucracy=amount_due,
                roster_check=hashlib.sha256(json.dumps(check).encode()).hexdigest())
    return args, person["index"], unit["index"]


def staff(world, facts, danger):
    if not amount(getattr(facts, "pending_bureaucracy", None)):
        return
    candidates = getattr(world, "commander_recruitment", None)
    if not candidates or "offers" not in candidates or "roster" not in candidates:
        return
    choice = recruit_choice(world, world.formations, candidates["roster"], candidates["offers"],
                            danger, facts.pending_bureaucracy)
    if choice:
        yield Decision("recruit_commander", choice[0], "为缺将的常备编队补充陆军将领，预留官僚")


def commander_assigned(args, tag, units, roster):
    members = [r for r in roster if r.get("name") == args["name"]]
    target = [u for u in units if u.get("name") == args["formation"]]
    return (len(members) == 1 and members[0].get("rank") == args["rank"] and len(target) == 1
            and target[0].get("tag") == tag and target[0].get("has_commander") is True
            and target[0].get("general") == args["name"]
            and sum(u.get("general") == args["name"] for u in units) == 1)


def internal_war(war, spec):
    name = war.get("name") or ""
    return any(k.casefold() in name.casefold() for k in spec["no_separate_peace"])


def protected_war(war, spec):
    return (not war.get("name") or internal_war(war, spec)
            or war.get("confirmed_loss") or war.get("losses") or war.get("settlement_blockers")
            or war.get("hostile_port") or war.get("settlement_error")
            or war.get("settlement_clear") is not True
            or war.get("negotiable") is not True or war.get("no_losses") is not True)


def goal_type(goal):
    """Identify the static 1.15 goal icon without interpreting localized titles."""
    icon = (goal.get("icon") or "").replace("\\", "/").lower()
    prefix = "gfx/interface/icons/war_goals/"
    if icon.startswith(prefix) and icon.endswith(".dds"):
        return icon[len(prefix):-4]


def loss_evidence(war):
    """Stable deal identity across a list reorder and an acceptance toggle."""
    teams = [sorted((r["tag"], r["negotiator"]) for r in war[s]) for s in ("attackers", "defenders")]
    goals = [sorted((g["side"], g["holder"], g["target"], g["name"], goal_type(g),
                     g["executed"], g.get("timer"), g.get("pressed")) for g in war[s])
             for s in ("goals", "timer_goals")]
    fields = (war["name"], war["proposer"], teams, goals)
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def loss_certificate(war, tag, spec, *, accepted=False):
    """Narrow exception for an incoming white offer *following* timer losses.

    The default lossless test remains false. Never abandon a contested mirror
    or one with positive occupation progress, or assume missing means zero.
    """
    policy = spec.get("loss_control") or {}
    opponent = war.get("proposer")
    rule = policy.get("terms", {}).get(opponent)
    if (not rule or not tag or not war.get("name") or internal_war(war, spec)
            or war.get("accepted") is not accepted
            or any(war.get(k) is not True for k in ("targeted", "leader", "negotiable", "peace_offered",
                   "white_peace", "confirmed_loss", "enforced_by_timer", "no_losses"))
            or (not accepted and any(war.get(k) is not True for k in ("must_ratify", "would_white", "would_accept")))
            or any(war.get(k) is not False for k in ("hostile_port", "settlement_clear", "stalemate"))
            or any(war.get(k) not in ([], ()) for k in ("settlement_blockers", "shared_regions",
                   "executed_against_player", "pressed_goals", "investment_rights"))
            or not amount(war.get("duration_days")) or war["duration_days"] < policy["minimum_days"]
            or not amount(war.get("support")) or not 0 <= war["support"] <= policy["support_ceiling"]):
        return None
    seen = set()
    for side, leader in (("attackers", opponent), ("defenders", tag)):
        team = war.get(side) or ()
        if [r.get("tag") for r in team if r.get("negotiator") is True] != [leader]:
            return None
        for r in team:
            member = r.get("tag")
            if not member or member in seen or r.get("negotiator") is not (member == leader):
                return None
            seen.add(member)
            if member == opponent and (not amount(r.get("support"))
                    or not war["support"] + policy["opponent_advantage"] <= r["support"] <= 100):
                return None
            if member == tag and r.get("support") != war["support"]:
                return None
    enemies = {r["tag"] for r in war["attackers"]}
    ports, audits = war.get("treaty_ports") or {}, war.get("port_audit") or {}
    if set(ports) != enemies or set(audits) != enemies:
        return None
    for member in enemies:
        audit = audits[member]
        if (ports[member] not in ([], ()) or not audit or audit.get("tag") != member or audit.get("error")
                or not amount(audit.get("count")) or audit["count"] < int(member == opponent) or audit.get("shared")):
            return None
    losses, mirrors, active = [], [], []
    for key in ("timer_goals", "goals"):
        for g in war.get(key) or ():
            name, kind = g.get("name"), goal_type(g)
            if not name or g.get("article") is not False:
                return None
            if key == "timer_goals" and g.get("side") == "Initiator":
                if (kind != rule["executed"] or g.get("target") != tag or g.get("holder") != opponent
                        or g.get("executed") is not True or g.get("timer") is not True):
                    return None
                losses.append(name)
                continue
            if (kind not in rule["mirrors"] or g.get("target") != opponent or g.get("holder") != tag
                    or g.get("executed") is not False or g.get("contested") is not False
                    or not amount(g.get("enforcement")) or g["enforcement"] != 0):
                return None
            if key == "timer_goals" and g.get("side") == "Target" and g.get("timer") is False:
                mirrors.append((name, kind))
            elif key == "goals" and g.get("side") == "Defenders" and g.get("pressed") is False:
                active.append((name, kind))
            else:
                return None
    if (not losses or len(losses) != len(mirrors) or len(losses) != len(set(losses))
            or len(set(mirrors)) != len(mirrors) or Counter(mirrors) != Counter(active)
            or Counter(losses) != Counter(war.get("losses") or ())):
        return None
    return loss_evidence(war)


def peace_command(war, tag, spec):
    """Status quo by default. A historical loss cannot be reversed by declining a deal."""
    if war.get("confirmed_loss"):
        return "accept" if loss_certificate(war, tag, spec) else None
    if protected_war(war, spec) or not tag:
        return None
    if war.get("peace_offered") is True:
        if (war.get("proposer") and war["proposer"] != tag and war.get("white_peace") is True
                and war.get("must_ratify") is True and war.get("accepted") is False):
            return "accept"
        return None
    # A defender need not wait for a support crisis to preserve the status quo.
    # The verification above applies even when the war is stalled.
    settle_early = war.get("targeted") is True or war.get("stalemate") is True
    if (war.get("peace_offered") is not False or war.get("leader") is not True
            or not amount(war.get("support")) or not 0 <= war["support"] <= 100
            or (not settle_early and war["support"] > spec["peace_support"])
            or war.get("would_white") is not True):
        return None
    if war.get("white_draft") is False:
        return "SetWhitePeace"
    if war.get("white_draft") is True and war.get("would_accept") is True:
        return "ProposePeaceDeal"
    return None


def defense_cost(world, units, total):
    c = world.country
    wage, goods = c.get("military_wages"), c.get("military_goods")
    if not total or not amount(wage) or not amount(goods):
        return None
    return max(1000, (wage + goods) * units / total * 1.5)


def _landing_need(landing, active, spec):
    """Count actual arrivals once, then reserve reinforcements still en route."""
    if landing.get("targeted") is not True or landing.get("ended") is not False:
        return 0
    if landing.get("defenders") is None or not all(landing.get(k) for k in ("war", "state", "invader")):
        return 0
    enemy = landing.get("attacking_units")
    if not amount(enemy) or enemy <= 0:
        # An empty roster warrants a first response. Do not drain other fronts
        # to reinforce an occupied post without evidence of attacking strength.
        if landing["defenders"]:
            return 0
        enemy = 0
    arrived = set(landing["defenders"])
    assigned = set(landing.get("assigned") or ()) - arrived
    present = landing.get("defending_units")
    if not amount(present) or present < 0:
        if arrived and not any(u["name"] in arrived for u in active):
            return 0
        present = sum(u.get("regular") or 0 for u in active if u["name"] in arrived)
    marching = sum(u.get("regular") or 0 for u in active if u["name"] in assigned
                   and (u.get("traveling") or (u.get("invasion") and u.get("target") == landing["state"]
                                               and u.get("invader") == landing["invader"])))
    return max(0, max(spec["minimum_defenders"], spec["landing_ratio"] * enemy) - present - marching)


def responses(world, urgent=False):
    """An interested third party stays out. Muster verified regular units in waves."""
    if world.wars is None or world.plays is None:
        return
    spec = config(world)
    units = available_units(world)
    forces = sum(u.get("regular") or 0 for u in units)
    danger = bool(world.wars or world.threatened)
    if not danger:
        if not urgent:
            for u in units:
                if combat_ready(u) and u.get("can_demobilize"):
                    yield Decision("demobilize", dict(name=u["name"]), "战争与直接博弈均已结束，节省军费")
        return
    tag = world.country.get("tag")
    for war in world.wars:
        cmd = peace_command(war, tag, spec)
        if cmd:
            args = dict(war=war["name"], command=cmd, proposer=war.get("proposer"))
            why = "无已兑现损失，争取白和"
            if war.get("confirmed_loss"):
                if len(world.wars) != 1 or any(i.get("ended") is not True for i in world.invasions):
                    continue
                args.update(loss_evidence=loss_evidence(war), losses=list(war["losses"]))
                why = "止损白和，已兑现" + "、".join(war["losses"]) + "，无新增条件，放弃未推进的收复目标"
            yield Decision("white_peace", args, why)
    active = [u for u in units if u.get("mobilized") or u.get("mobilizing")]
    assigned = {n for i in world.invasions if i.get("ended") is not True
                for key in ("defenders", "assigned") for n in i.get(key) or ()}
    # Only one deployment per war passes the monthly/weekly intent ledger.
    # Rank all competing landings before reserving any army.
    threats = [(_landing_need(i, active, spec), i) for i in world.invasions]
    for gap, i in sorted(threats, key=lambda pair: (pair[1].get("fighting") is True, pair[0]), reverse=True):
        if not gap:
            continue
        choices = [u for u in units if deployable(u) and u["name"] not in assigned
                   and u["name"] in (i.get("eligible") or ())]
        if choices:
            unit = max(choices, key=lambda u: (led(u), u["regular"], u.get("organization") or 0))
            assigned.add(unit["name"])
            args = dict(war=i["war"], state=i["state"], invader=i["invader"], name=unit["name"])
            if i["defenders"]:
                args["roster"] = sorted(i["defenders"])
            yield Decision("defend_invasion", args, "调动可用陆军保卫受到入侵的本国州")
    needed = strength_needed(world, spec, forces) - sum(u.get("regular") or 0 for u in active)
    if needed > 0:
        border = (any(frontier(w, spec, tag) for w in world.wars)
                  or any(target(p, tag) and p.get("initiator_tag") in spec.get("frontier_partners", ())
                         for p in world.plays))
        choices = sorted((u for u in units if may_mobilize(u)),
                         key=lambda u: (not led(u), border and not frontier_base(u, spec),
                                        -(u.get("organization") or 0), -u["regular"]))
        for u in choices[:spec["mobilize_per_check"]]:
            yield Decision("mobilize", dict(name=u["name"], units=u["regular"],
                                            weekly=defense_cost(world, u["regular"], forces)),
                           f"直接威胁，仍需约 {needed:.0f} 个常备营")
            needed -= u["regular"]
            if needed <= 0:
                break
    # Use conscripts only when regular forces are already committed and a
    # landing or critical war support makes extra labor disruption justified.
    if world.wars and not any(may_mobilize(u) for u in units) and (
            any(i.get("targeted") and i.get("ended") is False for i in world.invasions) or
            any(amount(w.get("support")) and w["support"] <= 25 for w in world.wars)):
        for u in active:
            if (u.get("can_raise") and u.get("raised") is False and combat_ready(u)
                    and (u.get("conscripts") or 0) > 0):
                yield Decision("raise_conscripts", dict(name=u["name"], units=u["conscripts"],
                               weekly=defense_cost(world, u["conscripts"], forces)), "战况危急，补充已动员军团")
                break
    if not urgent and world.wars:
        yield from orders(world, spec, units)


def orders(world, spec, units):
    """Hold against an invasion. Let the army advance in domestic or reconquest wars."""
    eligible = {u["name"]: u for u in units if combat_ready(u)
                and not u.get("in_battle") and not u.get("traveling")}
    homeland = (world.threatened or any(w.get("targeted") for w in world.wars)
                or any(i.get("targeted") and i.get("ended") is False for i in world.invasions))
    internal = any(internal_war(w, spec) or w.get("no_losses") is False or w.get("confirmed_loss") is True
                   or (w.get("hostile_port") and world.country.get("opium_target")) for w in world.wars)
    if not (homeland or internal):
        return
    guarding = {name for i in world.invasions if i.get("targeted") and i.get("ended") is False
                for key in ("assigned", "defenders") for name in i.get(key) or ()}
    tag = world.country.get("tag")
    border = any(frontier(w, spec, tag) for w in world.wars)
    counter = None
    if border and len(world.wars) == 1 and not any(i.get("ended") is not True for i in world.invasions):
        war = world.wars[0]
        choices = [c for c in world.commanders if c.get("formation") in eligible
                   and may_counter(war, spec, tag, c, eligible[c["formation"]])]
        if choices:
            counter = max(choices, key=lambda c: (c.get("current") in spec["advance_orders"],
                                                   c["advantage"], eligible[c["formation"]]["regular"]))
    names = Counter(r.get("name") for r in world.commanders)
    for row in world.commanders:
        if not row.get("name") or names[row["name"]] != 1:
            continue
        hold = (homeland and not internal) or row.get("formation") in guarding
        if border:
            hold = row is not counter
        preferred = spec["defend_orders"] if hold else spec["advance_orders"]
        if row.get("formation") not in eligible or row.get("current") in preferred or row.get("pending"):
            continue
        order = next((o for o in preferred if o in row["choices"]), None)
        if order:
            args = dict(name=row["name"], formation=row["formation"], order=order)
            if border and not hold:
                args.update(front=row["front"], war=war["name"])
            yield Decision("commander_order", args, "防御本土" if hold else
                           "优势前线局部反击，阻止敌方兑现目标" if border else "收复失地")


def may_counter(war, spec, tag, commander, unit):
    """Only an already deployed general at an advantageous front may counter."""
    leader = frontier(war, spec, tag)
    if (not leader or not war.get("name") or not amount(war.get("support")) or war["support"] <= 25
            or war.get("peace_offered") is not False or not combat_ready(unit)
            or any(unit.get(k) is not False for k in ("in_battle", "traveling", "invasion"))
            or unit.get("at_front") is False or commander.get("at_front") is not True or not commander.get("front")
            or not amount(commander.get("advantage")) or not spec["counterattack_advantage"] <= commander["advantage"] <= 100
            or not amount(unit.get("organization")) or not .75 <= unit["organization"] <= 1
            or not amount(unit.get("regular")) or unit["regular"] <= 0):
        return False
    # An independence timer is stopped by contesting the aggressor's own
    # territory. Otherwise leave valuable defensive orders in place until
    # there is an actual mirror goal to recover.
    rules = spec.get("loss_control", {}).get("terms", {}).get(leader, {})
    for g in war.get("goals") or ():
        if g.get("executed") is not False or g.get("article") is not False:
            continue
        if (g.get("side") == "Attackers" and g.get("holder") == leader and g.get("target") == tag
                and goal_type(g) == rules.get("executed") == "independence"):
            return True
        if (war.get("confirmed_loss") is True and g.get("side") == "Defenders" and g.get("holder") == tag
                and g.get("target") == leader and goal_type(g) in rules.get("mirrors", ())):
            return True
    return False


def modernization(world):
    """Price the entire source cohort at the most expensive unlocked upgrade."""
    if world.wars is None or world.wars or world.threatened or not world.army:
        return
    if any(r.get("upgrading") for r in world.army):
        return
    treasury = Treasury.read(world.country)
    if treasury.emergency or treasury.balance <= 0:
        return
    spec = config(world)
    units = spec["infantry"]
    targets = [i for i, unit in enumerate(units) if unit.get("tech") in world.researched]
    if not targets:
        return
    best = max(targets)
    for row in sorted(world.army, key=lambda r: r["expected_regular"]):
        count = row["expected_regular"]
        if (not row.get("can_upgrade") or row.get("upgrading") is not False or not count or row["group"] != "infantry"
                or count != row["regular"]):
            continue
        current = next((i for i, unit in enumerate(units) if row["type"] in unit["names"]), None)
        if current is None or current >= best:
            continue
        added = {g: (n - units[current]["inputs"].get(g, 0)) * count
                 for g, n in units[best]["inputs"].items() if n > units[current]["inputs"].get(g, 0)}
        if not added or not arms_available(world.prices, added, spec["arms_ratio"]):
            continue
        bill = 1.5 * sum(n * world.prices[g]["price"] for g, n in added.items())
        if treasury.balance <= bill or not treasury.covers(bill):
            continue
        yield Decision("upgrade_army", dict(name=row["name"], type=row["type"], units=count,
                                            inputs=added, weekly=bill), "军需供给充足，分批更新步兵装备")
        return


def arms_available(prices, added, max_ratio):
    for g, n in added.items():
        market = prices.get(g, {})
        sell, buy, price = (market.get(k) for k in ("sell", "buy", "price"))
        if not all(amount(v) for v in (buy, sell, price)) or sell <= 0 or buy < 0 or price <= 0:
            return False
        if (buy + n) > sell * max_ratio:
            return False
    return True
