"""Read the journal catalogue and evaluate observable Jomini conditions.

An unobserved scope is unknown. In particular, conditions under another
country, an unresolved scripted variable or an inactive branch must never
become orders for the player merely because they contain a law or tech key.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from math import isfinite
from operator import eq, ge, gt, le, lt, ne
from pathlib import Path
import re


CATALOG = Path(__file__).resolve().parents[1] / "data" / "journal_entries.json"
COMPARE = {"=": eq, "==": eq, "?=": eq, "!=": ne, "<": lt, "<=": le, ">": gt, ">=": ge}
LOGIC = {"and", "or", "nor", "not", "nand"}
WRAPPERS = {"custom_tooltip", "hidden_trigger", "scope:journal_entry", "root"}
COUNTRY = {
    "literacy_rate": "literacy", "government_legitimacy": "legitimacy",
    "legitimacy": "legitimacy", "authority": "authority", "bureaucracy": "bureaucracy",
    "prestige": "prestige", "gdp": "gdp", "population": "population",
    "average_sol": "sol", "root.average_sol": "sol", "num_battalions": "army_size",
    "army_size": "army_size", "influence": "influence",
}
VOTING = {"law_landed_voting", "law_wealth_voting", "law_census_voting", "law_universal_suffrage"}
MONARCHY = {"law_monarchy", "law_social_monarchy"}
# common/country_ranks/00_country_ranks.txt, not the ordinal GDP ranking.
RANK = {"great_power": 7, "major_power": 6, "minor_power": 4, "insignificant_power": 2,
        "unrecognized_major_power": 5, "unrecognized_regional_power": 3, "unrecognized_power": 1,
        "decentralized_power": 0}
RECOGNIZED = frozenset({2, 4, 6, 7})
RANKINGS = ("gdp_ranking", "gdp_per_capita_ranking", "sol_ranking")
INSTITUTIONS = {
    "institution_schools": ("教育", "Education"), "institution_police": ("执法", "Law Enforcement"),
    "institution_home_affairs": ("内务", "Home Affairs"), "institution_health_system": ("卫生系统", "Health System"),
    "institution_social_security": ("社会保障", "Social Security"),
    "institution_workplace_safety": ("工作场所安全部门", "Workplace Safety Office"),
    "institution_colonial_affairs": ("殖民事务", "Colonial Affairs"),
}


@lru_cache(maxsize=1)
def catalog():
    try:
        data = json.loads(CATALOG.read_text(encoding="utf-8-sig"))
        if not isinstance(data.get("entries"), dict):
            raise ValueError("entries")
        return data
    except (OSError, ValueError, AttributeError) as exc:
        # A modded installation can still expose active instances at runtime.
        return {"entries": {}, "error": f"journal_entries.json / {type(exc).__name__}"}


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    raw = str(value).strip().replace(",", "")
    try:
        parsed = float(raw.removesuffix("%")) / (100 if raw.endswith("%") else 1)
    except (ValueError, OverflowError):
        return None
    return parsed if isfinite(parsed) else None


def integer(value, minimum=0):
    n = number(value)
    return int(n) if n is not None and n.is_integer() and n >= minimum else None


def recognition_contact(world):
    """Recognition requires one great power at +50, not a high prestige ranking."""
    relations = getattr(world, "partner_relations", None) or {}
    partners = {tag: number(relations.get(tag)) for tag, rank in world.partner_ranks.items() if rank == 7}
    reached = any(n is not None and n >= 50 for n in partners.values())
    if reached:
        return True, partners, "relations"
    # A partner sample is not a world census. The live JE tooltip resolves
    # the existential condition even if the qualifying power is outside it.
    for entry in world.journal.get("journal_entries", ()):
        if entry.get("key") != "je_earn_recognition":
            continue
        for outcome in entry.get("outcomes", ()):
            value = text(outcome.get("conditions"), 500)
            match = re.search(r"([（(]\*[）)]|X)\s*任意国家.{0,40}列强.{0,40}关系大于等于\s*50\b", value)
            if match:
                return match[1] != "X", partners, "journal"
    if partners and all(n is not None for n in partners.values()):
        return False, partners, "sample"
    return None, partners, "unobserved"


def text(value, limit=180):
    """Reject empty localization keys and bridge field errors."""
    if not isinstance(value, str) or value.startswith("\x01"):
        return ""
    value = " ".join(value.split())
    if re.fullmatch(r"(?:je_|JOURNAL_ENTRY_)[\w.]+", value):
        return ""
    return value[:limit]


def nodes(tree):
    if isinstance(tree, (list, tuple)):
        for row in tree:
            if isinstance(row, (list, tuple)) and len(row) == 3 and isinstance(row[0], str):
                yield row


def scalar(tree, key):
    return next((v for k, _, v in nodes(tree) if k == key and isinstance(v, str)), None)


def law_alternatives(gd, tree):
    """Only equivalent, positive domestic law leaves form an actionable OR."""
    choices = []
    for key, op, value in nodes(tree):
        if key in ("text", "desc"):
            continue
        if key in ("has_law", "has_law_or_variant") and op == "=" and isinstance(value, str):
            law = value.removeprefix("law_type:")
            if law not in gd.laws:
                return ()
            choices.append(law)
        elif key.lower() in ("or", "custom_tooltip", "hidden_trigger"):
            nested = law_alternatives(gd, value)
            if not nested or (key.lower() != "or" and len(nested) != 1):
                return ()
            choices.extend(nested)
        else:
            # Mixed AND, negation, scripted conditions and foreign scopes
            # require their own proof. Do not flatten them into a law menu.
            return ()
    return tuple(dict.fromkeys(choices))


def effects(tree):
    """Potential effects, including conditional ones. Never assume they have fired."""
    for key, _, value in nodes(tree):
        if key == "trigger_event":
            yield key, value if isinstance(value, str) else scalar(value, "id")
        elif key in ("events", "random_events") and isinstance(value, (list, tuple)):
            for row in value:
                if len(row) == 3 and isinstance(row[2], str) and "." in row[2]:
                    yield "trigger_event", row[2]
        elif key not in ("limit", "show_as_tooltip", "trigger", "text"):
            yield key, value if isinstance(value, str) else scalar(value, "name")
            yield from effects(value)


def event_roles(spec):
    for path in spec.get("outcomes", ()):
        for field in ("effect", "effect_all_involved"):
            for key, name in effects(path.get(field)):
                if key == "trigger_event" and name:
                    yield name, path["kind"]
    for field in ("immediate", "on_monthly_pulse", "on_weekly_pulse", "on_yearly_pulse"):
        for key, name in effects(spec.get(field)):
            if key == "trigger_event" and name:
                yield name, "related"


def factors(check, spec, library):
    """Expose observed contributions without turning a subtotal into a forecast."""
    for bar in spec.get("scripted_progress_bar", ()):
        script = library.get("progress_bars", {}).get(bar, {})
        for interval in ("weekly_progress", "monthly_progress", "yearly_progress"):
            if interval not in script:
                continue
            conditions, unknown, subtotal = [], [], 0
            for kind, _, clause in nodes(script[interval]):
                limit = next((v for k, _, v in nodes(clause) if k == "limit"), None)
                if kind == "progress_condition":
                    outcome = check.evaluate(limit)
                    updates = [(k, v) for k, _, v in nodes(clause) if k in ("add", "subtract")]
                else:
                    outcome = Check(True)
                    updates = [(kind, clause)] if kind in ("add", "subtract") else []
                value = None
                if len(updates) == 1:
                    change, detail = updates[0]
                    if isinstance(detail, str):
                        value = number(detail)
                    else:
                        terms = [(k, v) for k, _, v in nodes(detail) if k != "desc"]
                        if len(terms) == 1 and terms[0][0] in ("value", "add"):
                            value = number(terms[0][1])
                    if change == "subtract" and value is not None:
                        value = -value
                if bar == "earn_recognition_progress_bar" and any(k == "any_scope_treaty" for k, _, _ in nodes(limit)):
                    # The game adds one per active treaty in which the player
                    # receives an embassy. Sending an embassy does not count.
                    value = integer(getattr(check.world, "embassy_count", None))
                    outcome = (Check(value > 0, (f"本国收到的使馆条款 {value}",)) if value is not None
                               else Check(None, missing=("embassy_count",)))
                if outcome.met is None or (outcome.met and value is None):
                    unknown.extend(outcome.missing or [f"{bar}.{interval}.{kind}"])
                elif outcome.met and value is not None:
                    subtotal += value
                if outcome.facts:
                    conditions.append(dict(met=outcome.met, delta=value, test=outcome.facts[0]))
            yield dict(bar=bar, interval=interval, observed_subtotal=subtotal,
                       missing=list(dict.fromkeys(unknown)), conditions=conditions)


def compare(actual, op, goal):
    if actual is None or goal is None or op not in COMPARE:
        return None
    if type(actual) is bool:
        if goal not in ("yes", "no", True, False) or op not in ("=", "?=", "==", "!="):
            return None
        goal = goal in ("yes", True)
    elif isinstance(actual, (float, int)):
        goal = number(goal)
        if goal is None:
            return None
    elif op not in ("=", "?=", "==", "!="):
        return None
    return COMPARE[op](actual, goal)


@dataclass(frozen=True)
class Check:
    met: bool | None
    facts: tuple = ()
    missing: tuple = ()
    # Only unmet, positively identified objectives may affect ranking.
    targets: tuple = ()


def combine(parts, mode="and"):
    parts = tuple(parts)
    if not parts:
        return Check(None, missing=("empty_condition",))
    any_of = mode in ("or", "nor")
    inverse = mode in ("not", "nor", "nand")
    values = {p.met for p in parts}
    result = any_of if any_of in values else None if None in values else not any_of
    if inverse and result is not None:
        result = not result
    def merged(key):
        return tuple(dict.fromkeys(value for p in parts for value in getattr(p, key)))
    # Without a verified choice of branch, do not try to satisfy every OR arm.
    targets = () if inverse or any_of or result is True else merged("targets")
    return Check(result, merged("facts")[:12], merged("missing")[:20], targets)


def count_match(rows, op, goal, portion):
    """Check a count/percentage even with unknown members via conservative bounds."""
    if not rows:
        return False
    if goal == "all":
        return combine(rows).met
    low = sum(r.met is True for r in rows)
    high = low + sum(r.met is None for r in rows)
    divisor = len(rows) if portion else 1
    values = {compare(i / divisor, op, goal) for i in range(low, high + 1)}
    return values.pop() if len(values) == 1 else None


class Conditions:
    def __init__(self, gd, world, entry, spec, progress):
        self.gd, self.world, self.entry = gd, world, entry
        self.spec, self.progress = spec, progress
        self.laws = {row.key for row in world.laws.values() if row.key}

    def evaluate(self, tree, mode="and", state=None, building=None):
        parts = []
        branch = None
        for key, op, value in nodes(tree):
            k = key.lower()
            if k in {"text", "desc", "localization_key"}:
                continue
            if k in ("trigger_if", "trigger_else_if", "trigger_else"):
                if k == "trigger_if":
                    branch = False
                if branch is not False:
                    continue
                limit = next((sub for n, _, sub in nodes(value) if n == "limit"), None)
                test = self.evaluate(limit, "and", state, building) if limit is not None else Check(True)
                branch = test.met
                if branch is None:
                    parts.append(Check(None, missing=test.missing or ("trigger_if.limit",)))
                elif branch:
                    body = [row for row in nodes(value) if row[0] != "limit"]
                    parts.append(self.evaluate(body, "and", state, building))
                else:
                    # An unmet conditional limit imposes no additional requirement.
                    continue
            elif k in LOGIC or k in WRAPPERS:
                if k == "root":
                    part = self.evaluate(value)
                else:
                    part = self.evaluate(value, k if k in LOGIC else "and", state, building)
                children = list(nodes(value))
                if k == "or" and part.met is not True and state is None and building is None:
                    laws = law_alternatives(self.gd, children)
                    if laws:
                        part = Check(part.met, part.facts, part.missing, (("law_choice", *laws),))
                    elif any(t[0] in ("has_law", "has_law_or_variant") for t in children):
                        part = Check(part.met, part.facts, part.missing + ("law_choice.mixed_scope",))
                if (k == "not" and part.met is False and len(children) == 1 and state is None
                        and children[0][0] in ("has_law", "has_law_or_variant") and children[0][1] == "="
                        and isinstance(children[0][2], str)):
                    law = children[0][2].removeprefix("law_type:")
                    part = Check(False, part.facts, part.missing, (("exit", law),))
                parts.append(part)
            elif k == "calc_true_if":
                amount = next(((sign, n) for field, sign, n in nodes(value) if field == "amount"), None)
                tests = [self.evaluate([child], "and", state, building) for child in nodes(value)
                         if child[0] != "amount"]
                met = count_match(tests, *amount, False) if amount else None
                parts.append(Check(met, (f"满足 {sum(c.met is True for c in tests)}/{len(tests)} 个条件",),
                                   combine(tests).missing))
            elif k == "any_country" and self.entry.get("key") == "je_earn_recognition" and (
                    scalar(value, "country_rank") == "rank_value:great_power"
                    and scalar(value, "relations:root") == "relations_threshold:amicable"):
                met, partners, source = recognition_contact(self.world)
                parts.append(Check(met, (f"列强关系达 50：{met}（{source}）",) if met is not None else (),
                                   ("great_power.relations",) if met is None else ()))
            elif k in ("any_scope_state", "any_scope_building"):
                parts.append(self.scope(k, value, state))
            elif k in ("country_has_building_group_levels", "state_has_building_group_levels",
                       "scripted_bar_progress", "institution_investment_level"):
                parts.append(self.indexed(k, value, state))
            elif k.startswith("mg:") or k.startswith("sg:"):
                parts.append(self.good(k[3:], value))
            elif k in ("capital.market", "market_capital.market"):
                parts.append(self.evaluate(value))
            elif k == "capital" and all(name.startswith("sg:") for name, _, _ in nodes(value)):
                parts.append(self.evaluate(value))
            else:
                parts.append(self.atomic(key, op, value, state, building))
        return combine(parts, mode)

    def scope(self, kind, tree, state):
        states = kind == "any_scope_state"
        regions = (state,) if state else self.world.states
        if not regions or (not states and not any(region.buildings for region in regions)):
            return Check(None, missing=(kind,))
        clauses = [row for row in nodes(tree) if row[0] not in ("filter", "count", "percent")]
        filtr = next((v for k, _, v in nodes(tree) if k == "filter"), None)
        rule, op, goal = next((row for row in nodes(tree) if row[0] in ("count", "percent")), ("count", ">=", 1))
        choices = ((s, None) for s in regions) if states else (
            (s, b) for s in regions for b in s.buildings.values() if b.levels > 0)
        rows = []
        for s, b in choices:
            if filtr is not None:
                kept = self.evaluate(filtr, "and", s, b)
                if kept.met is None:
                    return Check(None, missing=kept.missing)
                if not kept.met:
                    continue
            result = self.evaluate(clauses, "and", s, b)
            if result.targets:
                eligible = not result.missing and all(compare(s.incorporated, sign, need) is True
                                                       for k, sign, need in clauses if k == "is_incorporated")
                hints = tuple((*t, s.id) if len(t) == 2 and t[0] in ("building", "pm", "group") else t
                              for t in result.targets) if eligible else ()
                result = Check(result.met, result.facts, result.missing, hints)
            rows.append(result)
        met = count_match(rows, op, goal, rule == "percent")
        desc = f"{kind} {sum(r.met is True for r in rows)}/{len(rows)}，{rule} {op} {goal}"
        gaps = tuple(dict.fromkeys(m for r in rows for m in r.missing))
        targets = set(t for r in rows for t in r.targets) if met is False else set()
        if not states:
            # A PM or staffing problem cannot be fixed by adding extra levels.
            key = scalar(clauses, "is_building_type") or scalar(filtr, "is_building_type")
            pm = scalar(clauses, "has_active_production_method")
            targets.clear()
            for region in regions:
                row = region.buildings.get(key)
                if row is None or met is not False:
                    continue
                if pm and row.levels > 0 and row.current_pms and pm not in row.current_pms:
                    targets.add(("pm", pm, region.id))
                elif row.can_queue and not row.queued and (not row.levels or any(
                        k == "level" and sign in (">=", ">") and compare(row.levels, sign, need) is False
                        for k, sign, need in clauses)):
                    targets.add(("building", key, region.id))
        return Check(met, (desc,), gaps[:12], tuple(sorted(targets)))

    def indexed(self, kind, tree, state):
        criteria = [(op, v) for k, op, v in nodes(tree) if k == "value"]
        if len(criteria) != 1:
            return Check(None, missing=(kind,))
        op, goal = criteria[0]
        actual = hint = None
        if kind == "institution_investment_level":
            name = scalar(tree, "institution")
            observed = self.world.institution_details or {}
            for local in INSTITUTIONS.get(name, ()):
                if local in observed:
                    actual = observed[local].level
                    hint = ("institution", local)
                    break
        elif kind == "scripted_bar_progress":
            name = scalar(tree, "name")
            bars = [p for p in self.progress if p["key"] == name]
            if len(bars) == 1:
                actual = bars[0]["value"]
        else:
            name = scalar(tree, "type")
            regions = (state,) if state else self.world.states if kind.startswith("country_") else ()
            if regions and all(r.buildings for r in regions) and name and name.startswith("bg_"):
                members = {k for k, v in self.gd.buildings.items() if v.get("group") == name}
                if members:
                    actual = sum(b.levels for r in regions for k, b in r.buildings.items() if k in members)
                    hint = ("group", name)
        return self.result(f"{kind}({name})", actual, op, goal, hint if op in (">", ">=") else None)

    def good(self, good, tree):
        checks = []
        row = self.world.prices.get(good) or {}
        for key, op, target in nodes(tree):
            if key.lower() in LOGIC:
                checks.append(combine([self.good(good, [n]) for n in nodes(target)], key.lower()))
                continue
            actual = None
            if key == "market_goods_pricier" and number(row.get("price")) is not None and number(row.get("base")):
                actual = number(row["price"]) / number(row["base"]) - 1
            elif key in ("import_tariff_level", "export_tariff_level"):
                side = "Import" if key.startswith("import") else "Export"
                policy = ((self.world.trade_policies or {}).get(good) or {}).get(side)
                actual = {"SubventionsLow": "low_subventions", "SubventionsHigh": "high_subventions",
                          "SubventionsMax": "max_subventions", "TariffsNone": "no_tariffs",
                          "TariffsLow": "low_tariffs", "TariffsHigh": "high_tariffs",
                          "TariffsMax": "max_tariffs"}.get(policy)
            checks.append(self.result(f"{good}.{key}", actual, op, target))
        return combine(checks)

    @staticmethod
    def result(key, actual, op, target, hint=None):
        met = compare(actual, op, target)
        if met is None:
            return Check(None, missing=(f"{key} {op} {target}",))
        return Check(met, (f"{key} {op} {target}（实测 {actual}）",), (), (hint,) if hint and not met else ())

    def atomic(self, key, op, value, state, building):
        w, country = self.world, self.world.country
        if not isinstance(value, str):
            return Check(None, missing=(key,))
        actual, hint = None, None
        if key == "always":
            actual = True
        elif key == "is_under_construction" and building:
            actual = building.queued > 0
        elif key == "is_being_incorporated" and state:
            actual = state.incorporating
        elif key == "is_incorporated" and state:
            actual = state.incorporated
        elif key == "turmoil" and state:
            actual = number(getattr(state, "turmoil", None))
        elif key == "has_building" and state:
            row = state.buildings.get(value)
            actual, hint = bool(row and row.levels), ("building", value)
            value = "yes"
        elif key == "is_building_type" and building:
            actual = building.key
        elif key == "level" and building:
            actual = building.levels
        elif key == "occupancy" and building:
            actual = building.employment
        elif key == "has_active_production_method" and building and building.current_pms:
            actual = value in building.current_pms
            value = "yes"
        elif state or building:
            # Do not accidentally evaluate a state's owner, capital or a
            # foreign party's legislation in the player's country scope.
            return Check(None, missing=(f"state.{key}",))
        elif key in ("has_law", "has_law_or_variant", "is_enacting_law"):
            law = value.removeprefix("law_type:")
            group = self.gd.laws.get(law, {}).get("group")
            if key == "is_enacting_law" and law in self.gd.laws:
                actual = (country.get("law_enactment") or {}).get("law") == law
            elif law in self.laws or (group in w.laws and w.laws[group].key):
                actual = law in self.laws
            key, value = f"{key}({law})", "yes"
            if op == "=":
                hint = ("law", law)
        elif key == "has_technology_researched" and value in self.gd.techs:
            actual = value in w.researched
            key, value, hint = f"technology({value})", "yes", ("tech", value)
        elif key == "has_journal_entry" and w.journal_keys is not None:
            actual = value in w.journal_keys
            key, value = f"journal({value})", "yes"
        elif key in COUNTRY:
            actual = country.get(COUNTRY[key])
            if op in (">", ">=") and key in ("literacy_rate", "bureaucracy", "average_sol"):
                hint = ("policy", COUNTRY[key])
        elif key in RANKINGS:
            actual = integer(country.get(key), 1)
        elif key == "taking_loans":
            credit, left = number(country.get("credit_max")), number(country.get("credit_left"))
            if credit is not None and left is not None:
                actual = credit - left > 1
            if value == "no":
                hint = ("policy", "cash")
        elif key == "has_modifier" and value in ("declared_bankruptcy", "opium_wars_lost"):
            actual = country.get("bankrupt" if value == "declared_bankruptcy" else "lost_opium_wars")
            key, value = f"has_modifier({value})", "yes"
        elif key == "exists" and value == "technology_being_researched":
            actual, value = bool(w.researching), "yes"
        elif key == "expanding_institution":
            for label in INSTITUTIONS.get(value, ()):
                institution = (w.institution_details or {}).get(label)
                if institution and institution.level is not None and institution.target is not None:
                    actual, value = institution.target > institution.level, "yes"
                    hint = ("institution", label)
                    break
        elif key == "country_rank":
            actual = country.get("rank")
            value = RANK.get(value.removeprefix("rank_value:"), value)
        elif key == "is_country_type" and country.get("rank") in RANK.values():
            rank = country["rank"]
            actual = "recognized" if rank in RECOGNIZED else "unrecognized" if rank else "decentralized"
        elif key == "is_at_war" and w.wars is not None:
            actual = bool(w.wars)
            if value == "no":
                hint = ("policy", "peace")
        elif key == "country_has_monarchy_law" and "lawgroup_governance_principles" in w.laws:
            actual = bool(self.laws & MONARCHY)
        elif key == "country_has_voting_franchise" and "lawgroup_distribution_of_power" in w.laws:
            actual = bool(self.laws & VOTING)
        elif key == "is_goal_complete":
            regular = next((p for p in self.progress if p["kind"] == "goal"), None)
            if regular and regular.get("target") and regular.get("value") is not None:
                actual = regular["value"] >= regular["target"]
        elif key.startswith("scripted_bar_progress("):
            bar_id = key.partition("(")[2].rstrip(")")
            bars = [p for p in self.progress if p.get("key") == bar_id]
            if len(bars) == 1:
                actual = bars[0]["value"]
        elif key == "var:china_warlord_explosion":
            actual = country.get("fragile_unity")
        elif key == "has_variable":
            mapping = {"china_warlord_explosion_loans": "loan_penalty", "opium_wars_target": "opium_target",
                       "opium_wars_unresolved": "opium_unresolved", "opium_wars_gave_in": "opium_conceded"}
            actual = country.get(mapping.get(value))
            key, value = f"has_variable({value})", "yes"
        elif key == "game_date":
            parts = value.split(".")
            if 1 <= len(parts) <= 3 and all(p.isdigit() for p in parts):
                year, month, day = [int(p) for p in parts] + [1] * (3 - len(parts))
                actual = w.date.year * 10000 + w.date.month * 100 + w.date.day
                value = year * 10000 + month * 100 + day
        return self.result(key, actual, op, value, hint if op != "!=" else None)
