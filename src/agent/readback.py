"""Read-only reconciliation after a lost action result. Never call a mutating API."""
from __future__ import annotations

import time
from types import SimpleNamespace

from agent import observe
from agent.actions import ActionResult
from agent.bridge import BridgeError, GameError
from agent.game import Clock
from agent.strategy import defense
from agent.strategy.diplomacy import declined_sway
from agent.treaties import EmbassyRequests, LawCommitments


def evidence(item, live):
    """Persist target identities and preconditions, never ephemeral UI indices."""
    k, x = item.kind, item.args
    record = dict(key=item.key, kind=k, args=observe.plain_data(x),
                  tag=live.country.get("tag"), date=str(live.date))
    if k == "build":
        state = live.state(x["state"])
        row = state.buildings[x["building"]]
        record.update(queued=row.queued, levels=row.levels, government=live.country.get("queue_government"))
    if k == "remove_decree":
        record.update(decrees=list(live.state(x["state"]).decrees), authority=live.country.get("authority"))
    return record


def confirmed(a, record):
    """Only exact, idempotently observable postconditions count as confirmed."""
    b, k, x = a.b, record["kind"], record["args"]
    if not Clock(b).paused():
        return False
    _, country, tax, research, date = observe.country(b)
    if str(date) != record["date"] or country.get("tag") != record["tag"]:
        return False
    if k == "build":
        count = record.get("government")
        if count is None or country.get("queue_government") != count + 1:
            return False
        state = next((s for s in observe.states(b, with_buildings=False) if s.id == x["state"]), None)
        if not state:
            return False
        observe.buildings(b, state)
        row = state.buildings.get(x["building"])
        return bool(row and row.levels == record["levels"] and row.queued == record["queued"] + 1
                    and any(r["state_id"] == state.id and r["building"] == row.key for r in a.construction_queue()))
    if k == "set_tax":
        return tax == x["level"]
    if k == "proposal" and x.get("kind") == "sway" and x.get("accept") is False:
        return declined_sway(x, a.proposals(), a.plays())
    if k == "research":
        return research == x["tech"]
    if k == "queue_research":
        return x["tech"] in a.research_queue()
    if k == "set_pm":
        path, _ = a._building_path(x["state"], x["building"])
        return bool(path and x["pm"] in a._pms(path))
    if k in ("subsidy", "privatize"):
        path, _ = a._building_path(x["state"], x["building"])
        if not path:
            return False
        field = "Building.IsSubsidized" if k == "subsidy" else "Building.CanBePrivatized"
        return a._probe(field, path) == ("1" if x.get("on", True) else "0")
    if k in ("pause", "resume"):
        return country.get("construction_paused") is (k == "pause")
    if k == "enact_law":
        return (country.get("law_enactment") or {}).get("law") == x["law"]
    if k == "upgrade_army":
        units = [row for row in observe.army_entries(b) if row["name"] == x["name"]
                 and row["group"] == "infantry" and row["type"] == x["type"]]
        return len(units) == 1 and units[0]["upgrading"] is True and units[0]["regular"] == x["units"]
    if k == "reform_government":
        return sorted(ig.name for ig in observe.interest_groups(b) if ig.in_gov) == sorted(x["names"])
    if k == "trade_policy":
        return observe.trade_policies(b).get(x["goods"], {}).get(x["side"]) == x["policy"]
    if k == "movement":
        matches = [row for row in a.movements() if row["name"] == x["name"]]
        return len(matches) == 1 and matches[0]["bolstered"] == x.get("on", True)
    if k == "toggle_consumption_tax":
        taxed = observe.consumption_taxes(b)
        return taxed is not None and (x["goods"] in taxed) == x["on"]
    if k == "set_decree":
        path = a._state_path(x["state"])
        return bool(path and x["decree"] in a._decrees(path))
    if k == "remove_decree":
        path = a._state_path(x["state"])
        expected = list(record.get("decrees") or ())
        if not path or expected.count(x["decree"]) != 1:
            return False
        expected.remove(x["decree"])
        before, after = record.get("authority"), country.get("authority")
        return (before is not None and after is not None and after > before
                and sorted(a._decrees(path)) == sorted(expected))
    if k == "set_institution":
        row = observe.institution_details(b).get(x["institution"])
        return bool(row and row.satisfies(x["level"]))
    if k == "request_embassy":
        found = EmbassyRequests(b).verify(x["partner"], 0, x["days"])
        return bool(found and found["target"] == record["tag"])
    if k == "law_commitment":
        return any(r["partner"] == x["partner"] and r["law"] == x["law"] and r["binding_days"] == x["days"]
                   and r["status"] in ("pending", "active") for r in LawCommitments(b).records())
    if k == "white_peace":
        wars = [w for w in a.wars() if w["name"] == x["war"]]
        if len(wars) != 1:
            return False
        war = wars[0]
        if x["command"] == "SetWhitePeace":
            return war.get("white_draft") is True
        if war.get("peace_offered") is not True or war.get("white_peace") is not True:
            return False
        if x["command"] == "ProposePeaceDeal":
            return war.get("proposer") == record["tag"]
        if x.get("loss_evidence"):
            spec = defense.config(SimpleNamespace(country=country))
            if defense.loss_certificate(war, record["tag"], spec, accepted=True) != x["loss_evidence"]:
                return False
        elif war.get("confirmed_loss"):
            return False
        return (x["command"] == "accept" and war.get("accepted") is True
                and war.get("proposer") not in (None, "", record["tag"]) and war["proposer"] == x.get("proposer"))
    if k == "recruit_commander":
        return defense.commander_assigned(x, record["tag"], a.formations(), a.commanders())
    if k == "defend_invasion":
        wars = [w for w in a.wars() if w["name"] == x["war"]]
        if len(wars) != 1:
            return False
        matched = [i for i in a.invasions(wars[0]["index"]) if i["state"] == x["state"]
                   and i["invader"] == x["invader"] and i.get("targeted") and i.get("ended") is False]
        units = [u for u in a.formations() if u["name"] == x["name"] and u["tag"] == record["tag"]]
        if len(matched) != 1 or len(units) != 1:
            return False
        invasion, unit = matched[0], units[0]
        return (x["name"] in (invasion.get("defenders") or ()) or
                (x["name"] in invasion.get("assigned", ()) and unit["traveling"] is True
                 and (unit.get("travel_days") or 0) > 0))
    if k in ("mobilize", "demobilize", "raise_conscripts"):
        found = [u for u in a.formations() if u["name"] == x["name"] and u["tag"] == record["tag"]]
        if len(found) != 1:
            return False
        row = found[0]
        if k == "raise_conscripts":
            return row["raised"] is True
        if k == "mobilize":
            return row["mobilizing"] is True or row["mobilized"] is True
        return row["mobilizing"] is False and row["mobilized"] is False
    if k == "journal":
        return (x["entry"] == "je_opium_obsession" and country.get("opium_target") is True
                and any(e["key"] == x["entry"] and any(button["name"] in ("取消鸦片禁令", "Remove the Ban on Opium")
                        for button in e["buttons"]) for e in a.journal().get("journal_entries", ())))
    return False


def verify(a, record, result):
    for delay in (0, .25, 1.0):
        if delay:
            time.sleep(delay)
        try:
            if confirmed(a, record):
                return ActionResult(True, result.action, "回执丢失后已核对实际状态，未重发",
                                    result.before, {"verified": record["key"]})
        except (GameError, BridgeError, ValueError):
            continue
    return result
