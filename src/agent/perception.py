"""Read-only bridge adapter for a consistent policy epoch."""
from agent import gamedata, observe
from agent.actions import Actions
from agent.bridge import PLAYER, GameError
from agent.game import Clock
from agent.strategy import config, decrees, diplomacy, politics, production
from agent.strategy.facts import fragile_points
from agent.treaties import LawCommitments


def capture(b, *, urgent=False, pm_offset=0):
    a = Actions(b)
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
    dp = spec.get("diplomacy", {})
    if dp.get("law_commitment"):
        extra["commitments"] = LawCommitments(b).records()
    if not urgent:
        # Only read the rotating industry sample and buildings with dedicated policies.
        sample = {(s.id, key) for s, key, _ in production.scan_rows(gamedata.get(), dto, pm_offset)}
        special = {production.SECTOR, production.UNIVERSITY, production.FINANCIAL}
        if spec.get("logging"):
            special.add(production.LOGGING)
        targets = {d.args["state"] for d in decrees.candidates(dto)}
        for s in dto.states:
            if s.id in targets:
                s.decrees = tuple(a._decrees(s.path))
            for key, row in s.buildings.items():
                if row.levels and (key in special or (s.id, key) in sample):
                    row.current_pms = tuple(a._pms(row.path))
        journal = a.journal()
        targets = politics.targets(dto) + [tuple(x) for x in config.fallback_route(dto)]
        route = politics.guard_fragile_unity(list(dict.fromkeys(targets)), fragile_points(journal))
        options = [] if dto.country.get("law_enactment") else observe.law_options(b, dto.laws, route)
        actions = {}
        for tag in dict.fromkeys(diplomacy.improve_targets(dto) + dp.get("tributary_targets", [])):
            try:
                actions[tag] = a.diplomatic_actions(tag)
            except (GameError, ValueError):
                continue  # target may no longer exist
        wars = a.wars()
        wages = {}
        for which in ("Government", "Military"):
            values = b.read_many([f"IsValid({PLAYER}.Set{which}WageLevel{level})" for level in observe.TAX_LEVELS])
            if values.count("0") == 1:
                wages[which] = observe.TAX_LEVELS[values.index("0")]
        extra.update(journal=journal, options=options, wages=wages, wars=wars,
                     army=observe.army_entries(b) if spec.get("military_targets") and not wars else (),
                     diplomacy=actions, bloc=a.bloc() if spec.get("power_bloc") else {},
                     movements=a.movements() if spec.get("movements", {}).get("bolster") else (),
                     research_queue=a.research_queue() if dto.researching else None)
    if not urgent or dto.government_queue:
        extra.update(researched=observe.researched(b), costs=observe.construction_costs(b))
    extra["events"] = a.events()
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
            "in_default", "bankrupt", "loan_penalty", "credit_left", "law_enactment")
    changes = [k for k in keys if country.get(k) != world.country.get(k)]
    if tax != world.tax_level or tech != world.researching:
        changes.append("tax_or_tech")
    return changes
