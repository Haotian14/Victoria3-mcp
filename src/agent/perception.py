"""Read-only bridge adapter for a consistent policy epoch."""
from agent import gamedata, observe
from agent.actions import AMENDMENTS
from agent.coverage import Coverage
from agent.bridge import PLAYER, GameError
from agent.game import Clock
from agent.strategy import config, decrees, defense, diplomacy, petitions, politics, production, research
from agent.strategy.facts import fragile_points
from agent.treaties import EmbassyRequests, LawCommitments


def conflict_readings(a, *, formations=True):
    wars, plays = a.wars(), a.plays()
    fields = dict(wars=wars, plays=plays)
    if formations or wars or plays:
        fields["formations"] = a.formations()
    if wars:
        fields["invasions"] = [dict(inv, war=war["name"]) for war in wars for inv in a.invasions(war["index"])]
    return fields


def capture(b, *, urgent=False, pm_offset=0):
    a = Coverage(b)
    if urgent:
        name, c, tax, tech, date = observe.country(b)
        dto = observe.Snapshot(date, name, c, tax, tech, {}, {}, [])
        dto.government_queue = observe.construction_queue(b)
        if dto.government_queue or c.get("subsidies"):
            dto.states = observe.states(b)
        extra = {}
    else:
        dto = observe.snapshot(b)
        extra = dict(proposals=a.proposals())
    spec = config.profile(dto)
    if not urgent and spec.get("construction_finance", {}).get("private_expansion"):
        # Private construction may occupy government slots. Only read the
        # list here. No policy is allowed to reorder or cancel private work.
        try:
            extra["private_queue"] = a.construction_queue(private=True)
        except GameError:
            extra["private_queue"] = None
    extra["events"] = a.events()
    event_keys = {str(event.get("key") or "") for event in extra["events"]}
    petition_event = petitions.EVENT in event_keys
    boxer_event = any(key.startswith("boxer_rebellion_events.") for key in event_keys)
    if urgent and (dto.country.get("opium_target") or petition_event or boxer_event):
        extra["journal"] = a.journal()
    if urgent and (petition_event or boxer_event or "communism.1" in event_keys):
        # The reply is itself a commitment. Evaluate all visible offers before
        # advancing even when the event interrupted an otherwise quiet week.
        dto.laws = observe.laws(b)
        dto.igs = observe.interest_groups(b)
        dto.institution_details = observe.institution_details(b)
        dto.institutions = list(dto.institution_details)
    if urgent and petition_event:
        petition_laws = petitions.targets(extra["journal"], extra["events"])
        extra["options"] = observe.law_options(b, dto.laws, petition_laws)
    dp = spec.get("diplomacy", {})
    if dp.get("law_commitment"):
        extra["commitments"] = LawCommitments(b).records()
    extra.update(conflict_readings(a, formations=not urgent or dto.country.get("opium_unresolved")))
    wars = extra["wars"]
    if wars and not urgent:
        extra["commanders"] = a.commander_orders()
    military = spec.get("defense", {})
    if (not urgent and military.get("commander_limit")
            and any(defense.vacant(u, dto.country.get("tag"), military) for u in extra["formations"])):
        try:
            roster = a.commanders()
            if len(roster) < military["commander_limit"]:
                offers = a.commanders(offers=True)
                extra["commander_recruitment"] = dict(roster=roster, offers=offers)
        except (ValueError, GameError):
            pass  # Optional enrollment evidence. Never infer an empty roster.
    if not urgent:
        # Only read the rotating industry sample and buildings with dedicated policies.
        sample = {(s.id, key) for s, key, _ in production.scan_rows(gamedata.get(), dto, pm_offset)}
        special = {production.SECTOR, production.UNIVERSITY, production.FINANCIAL, production.ADMIN}
        if spec.get("logging"):
            special.add(production.LOGGING)
        # Existing decrees count nationwide, even outside the current ranking
        # or when authority is already negative and no new order is affordable.
        decrees.inventory(dto, a)
        for s in dto.states:
            for key, row in s.buildings.items():
                if row.levels and (key in special or (s.id, key) in sample):
                    row.current_pms = tuple(a._pms(row.path))
        journal = a.journal()
        recognition = "je_earn_recognition" in (dto.journal_keys or ())
        if recognition:
            dto.country.update(observe.rankings(b))
            try:
                extra["embassy_count"] = a.embassy_count(dto.country.get("tag"))
            except GameError:
                extra["embassy_count"] = None
            if dp.get("recognition_request"):
                try:
                    extra["embassy_requests"] = EmbassyRequests(b).records()
                except GameError:
                    extra["embassy_requests"] = None
        land = dto.laws.get("lawgroup_land_reform")
        if land and land.key != "law_serfdom":
            extra["amendments"] = [dict(name=observe.plain(n), group=land.group, can_repeal=valid == "1")
                for n, valid in b.rows(AMENDMENTS, ["Amendment.GetNameNoFormatting", "IsValid(Amendment.Repeal)"],
                                       path=land.path)]
        targets = politics.targets(dto) + [tuple(x) for x in config.fallback_route(dto)]
        route = [] if dto.country.get("law_enactment") else politics.guard_fragile_unity(
            targets, fragile_points(journal))
        route.extend(petitions.targets(journal, extra["events"]))
        options = observe.law_options(b, dto.laws, list(dict.fromkeys(route)))
        actions = {}
        frontier = diplomacy.frontier_partners(dto)
        subjects = spec.get("defense", {}).get("frontier_subjects", ())
        partners = list(dp.get("law_commitment", {}).get("partners", ()))
        partners.extend(frontier)
        if recognition:
            partners.extend(diplomacy.improve_targets(dto))
        ranks = dict.fromkeys(partners)
        relations = {}
        for tag in dict.fromkeys(diplomacy.improve_targets(dto) + dp.get("tributary_targets", []) + partners):
            try:
                rows = a.diplomatic_actions(tag)
                if tag in partners:
                    path = [(a.country_ref(tag), 0)]
                    if tag in frontier:
                        if b.read("[Country.GetTagName]", path) != tag:
                            continue
                        if tag in subjects:
                            if b.read(f"[Country.IsSubjectOf({PLAYER}.Self)]", path) != "1":
                                continue
                            rows = [dict(r, our_subject=True) for r in rows]
                    rank = observe._f(b.read("[Country.GetRankNumber]", path))
                    if rank and 1 <= rank <= 7:
                        ranks[tag] = rank
                        if tag in frontier or (recognition and rank == 7):
                            relations[tag] = observe._f(b.read(f"[{PLAYER}.GetRelationsWith(Country.Self)|2]", path))
                actions[tag] = rows
            except (GameError, ValueError):
                continue  # target may no longer exist
        wages = {}
        for which in ("Government", "Military"):
            values = b.read_many([f"IsValid({PLAYER}.Set{which}WageLevel{level})" for level in observe.TAX_LEVELS])
            if values.count("0") == 1:
                wages[which] = observe.TAX_LEVELS[values.index("0")]
        extra.update(journal=journal, options=options, wages=wages, partner_ranks=ranks, partner_relations=relations,
                     army=observe.army_entries(b) if spec.get("military_targets") and not wars else (),
                     diplomacy=actions, bloc=a.bloc() if spec.get("power_bloc") else {},
                     movements=a.movements() if spec.get("movements", {}).get("bolster") else (),
                     research_queue=a.research_queue() if dto.researching else None)
    if not urgent or dto.government_queue:
        extra.update(researched=observe.researched(b), costs=observe.construction_costs(b))
    if (not urgent and spec.get("research") and not extra.get("research_queue")
            and research.due(dto)):
        targets = research.next_steps(gamedata.get(), dto, extra["researched"])
        extra["technology_costs"] = observe.technology_costs(b, targets)
        extra["technology_spread"] = observe.technology_spread(b, targets, dto.researching)
    if Clock(b).date() != dto.date:
        raise GameError("采集期间日期改变，请暂停后重新规划")
    return observe.WorldSnapshot.capture(dto, **extra)


def drift(b, world):
    """Check before the first send, when a full replan is still safe."""
    _, country, tax, tech, date = observe.country(b)
    if date != world.date or country.get("tag") != world.country.get("tag"):
        raise GameError("国家或日期变化，不能继续执行旧计划")
    keys = ("money", "balance", "expenses", "legitimacy", "bureaucracy", "authority",
            "construction_paused", "construction", "private_construction_used", "queue_government",
            "queue_private", "investment_income", "investment_pool", "investment_pool_change",
            "in_default", "bankrupt", "loan_penalty", "credit_left", "law_enactment")
    changes = [k for k in keys if country.get(k) != world.country.get(k)]
    if tax != world.tax_level or tech != world.researching:
        changes.append("tax_or_tech")
    return changes
