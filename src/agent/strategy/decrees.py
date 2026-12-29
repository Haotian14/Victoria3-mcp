"""Reconcile national decree limits with live state rosters before spending authority."""

from __future__ import annotations

from agent.bridge import FIELD_ERROR, GameError
from agent.observe import Snapshot, StateRow
from agent.strategy.config import Decision, profile
from agent.strategy.facts import amount


def authority_cost(snap, name):
    """1.15.3 base costs. Never rely on a discount or a pending refund."""
    opt = profile(snap).get("decrees", {}).get(name, {})
    return opt.get("authority_cost", 50 if opt.get("only_famine") else 100)


def inventory(snap, actions):
    """Read every state including unincorporated ones, even at negative authority."""
    if not profile(snap).get("decrees"):
        return
    for state in snap.states:
        try:
            state.decrees = tuple(actions._decrees(state.path))
        except GameError:
            # Preserve the bridge's missing-value convention. An empty list
            # instead would incorrectly release an occupied national slot.
            state.decrees = (FIELD_ERROR,)


def _complete(world):
    states = world.states
    return (len({s.id for s in states}) == len(states) and
            all(s.id >= 0 and s.decrees is not None and
                all(isinstance(k, str) and k and not k.startswith(FIELD_ERROR) for k in s.decrees)
                and len(s.decrees) == len(set(s.decrees)) for s in states))


def _road_clear(state, relief, observed_gain):
    """Avoid mistaking the decree's own infrastructure for lasting surplus."""
    cap, used = state.infrastructure, state.infrastructure_usage
    if (not amount(cap) or not amount(used) or used < 0 or state.isolated or state.famine is not False
            or relief.intersection(state.decrees) or any(r.queued for r in state.buildings.values())):
        return False
    # The base population contribution caps at +20 before local modifiers.
    # Reserve twice that or the observed activation jump, whichever is larger.
    return cap - max(40., observed_gain) >= used + max(5., used * .1)


def history(world, memory=None):
    """A compact census for consecutive monthly observations, safe to save as JSON."""
    spec = profile(world).get("decrees") or {}
    if not spec or not _complete(world):
        return {}
    month = world.date.year * 12 + world.date.month
    tag = world.country.get("tag")
    last = (getattr(memory, "previous", {}) or {}).get("decrees") or {}
    prior = last.get("states", {}) if last.get("month") == month - 1 and last.get("tag") == tag else {}
    roads = {name for name, opt in spec.items() if not name.startswith("_") and opt.get("only_infra_overuse")}
    relief = {name for name, opt in spec.items() if not name.startswith("_") and opt.get("only_famine")}
    records = {}
    for state in world.states:
        sid = str(state.id)
        old = prior.get(sid, {})
        if old.get("name") != state.name:
            old = {}
        active = sorted(name for name in state.decrees if name in spec)
        before = set(old.get("active", ()))
        cooldown = {k: v for k, v in old.get("cooldown", {}).items() if v > month}
        for name in before.difference(active, relief):
            cooldown[name] = month + 3
        record = dict(name=state.name, active=active, cooldown=cooldown)
        if amount(state.infrastructure):
            record["capacity"] = state.infrastructure
        if roads.intersection(active):
            gain = old.get("road_gain", 0.)
            if not roads.intersection(before) and "capacity" in old and "capacity" in record:
                gain = max(0., record["capacity"] - old["capacity"])
            record["road_gain"] = gain
            if _road_clear(state, relief, gain):
                record["clear_months"] = min(3, old.get("clear_months", 0) + 1)
        records[sid] = record
    return dict(month=month, tag=tag, states=records)


def _pick_states(snap: Snapshot, opt: dict) -> list[StateRow]:
    if opt.get("only_famine"):
        rows = [s for s in snap.states if s.incorporated and s.famine]
        return sorted(rows, key=lambda s: (-(s.population or 0), s.id))
    if opt.get("only_infra_overuse"):
        rows = [s for s in snap.states
                if s.incorporated and not s.isolated
                and amount(s.infrastructure) and amount(s.infrastructure_usage)
                and s.infrastructure_usage > s.infrastructure]
        return sorted(rows, key=lambda s: (s.infrastructure - s.infrastructure_usage, s.id))
    min_pop = float(opt.get("min_population") or 0)
    rows = [s for s in snap.states
            if s.incorporated and not s.isolated and (s.population or 0) >= min_pop]
    return sorted(rows, key=lambda s: (-(s.population or 0), s.id))


def candidates(snap: Snapshot, memory=None, *, authority_at_risk=0.) -> list[Decision]:
    country = profile(snap)
    spec = {k: v for k, v in country.get("decrees", {}).items() if not k.startswith("_")}
    authority = snap.country.get("authority")
    census = history(snap, memory)
    if not spec or not amount(authority) or not census:
        return []
    blocked = getattr(memory, "blocked", {})
    month = census["month"]
    recent = {name for row in census["states"].values() for name in row["cooldown"]}
    active = {name: [s for s in snap.states if name in s.decrees] for name in spec}
    slots = {name: int(opt.get("max_states", 1)) - len(active[name]) for name, opt in spec.items()}
    relief, optional, retire = [], [], []
    for name, opt in spec.items():
        # Keep existing orders even if two provinces exchange population ranks.
        if name in recent and not opt.get("only_infra_overuse"):
            continue
        room = max(0, slots[name])
        for s in _pick_states(snap, opt):
            if not room:
                break
            if (name in s.decrees or name in census["states"][str(s.id)]["cooldown"]
                    or blocked.get(f"set_decree:{name}:{s.id}", 0) > month):
                continue
            (relief if opt.get("only_famine") else optional).append((s, name))
            room -= 1
    required = sum(authority_cost(snap, name) for _, name in relief) + authority_at_risk
    shortage = authority < required
    for name, rows in active.items():
        opt = spec[name]
        # Famine may have disappeared because of relief. Devastation,
        # harvest conditions and starving pops also keep the decree valid.
        # The game rechecks these weekly. Never revoke on HasFamine alone.
        if opt.get("only_famine"):
            continue
        for s in rows:
            if blocked.get(f"remove_decree:{name}:{s.id}", 0) > month:
                continue
            if opt.get("only_infra_overuse"):
                if census["states"][str(s.id)].get("clear_months", 0) < 3:
                    continue
                retire.append((0, 0., s.id, name, "连续三个月扣除养护加成仍有基建余量"))
            elif (shortage or slots[name] < 0) and amount(s.population):
                why = ("超出全国名额" if slots[name] < 0 else "权威不足，优先保障灾区" if relief
                       else "为贸易改革预留权威" if authority_at_risk else "权威赤字")
                retire.append((1 if slots[name] < 0 else 2, s.population, s.id, name, why))

    out: list[Decision] = []
    if retire:
        _, _, sid, name, reason = min(retire)
        out.append(Decision("remove_decree", dict(state=sid, decree=name),
                            f"{reason}，撤销{snap.state(sid).name}的「{name}」"))
    # Only spend authority we already have. A removal may be rejected.
    reserve = max(authority_at_risk, country.get("industrialization", {}).get("authority_reserve", 100))
    remaining = authority
    for s, name in relief + ([] if retire or shortage else optional):
        cost = authority_cost(snap, name)
        if remaining < cost + (0 if spec[name].get("only_famine") else reserve):
            continue
        remaining -= cost
        out.append(Decision("set_decree", dict(state=s.id, decree=name),
                            f"{s.name} 颁布「{name}」（人口 {s.population or 0:,.0f}）"))
    return out
