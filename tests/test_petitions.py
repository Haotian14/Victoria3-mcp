"""Observations and obligations in the 1.15.3 government petition chain."""
import json
from dataclasses import replace

import pytest

from agent import gamedata
from agent.game import Date
from agent.memory import Memory
from agent.observe import IGRow, LawOption, LawRow
from agent.strategy import events, petitions, plan, politics
from agent.strategy.allocation import coordinate
from agent.strategy.facts import derive
from pipeline_support import world
from test_qing import forecast


GD = gamedata.get()
GROUP = "lawgroup_labour_associations"
LAW = "law_anti_strike_laws"
EDUCATION = "lawgroup_education_system"
SCHOOLS = "law_public_schools"


def bill(key=LAW, **overrides):
    group = GD.laws[key]["group"]
    opt = LawOption(group, key, GD.name("laws", key), [], True, "", .45, .35, .1, .1)
    return replace(opt, **overrides)


def petition(**changes):
    entry = dict(key=petitions.PETITION, instance_id="42", status="士大夫请愿通过反罢工法。",
                 timeout_days="239", buttons=[dict(name="撤销请愿", possible=True),
                                              dict(name="申请延期", possible=True, cost=0)])
    return {**entry, **changes}


def view(*entries, options=None, current="law_guild_system", wars=(), commitments=(), **changes):
    s = forecast(**{**dict(legitimacy=100, bureaucracy=1223.4, bureaucracy_income=14416.77,
                           institution_level_cost=-4171, fragile_unity=4), **changes})
    s.laws[GROUP] = LawRow(GROUP, current, "行会制度", [])
    s.laws[EDUCATION] = LawRow(EDUCATION, "law_no_schools", "无学校", [])
    s.laws["lawgroup_army_model"] = LawRow("lawgroup_army_model", "law_peasant_levies", "征召农兵", [])
    s.igs = [IGRow(0, "士大夫", .48, True, False), IGRow(1, "军队", .18, False, False)]
    return world(s, journal={"journal_entries": entries}, wars=wars, commitments=commitments,
                 options=[bill()] if options is None else options)


def decisions(w, blocked=None):
    return list(petitions.candidates(GD, w, derive(GD, w), blocked or {}))


def request():
    # Deliberately shuffled. In a real event some options can be hidden.
    return dict(key=petitions.EVENT, title="士大夫向政府请愿", description="士大夫向政府正式请愿，希望通过反罢工法。",
                options=[
                    dict(enabled=True, option=8, text="他们必须明白，目前的形势不允许这样做。"),
                    dict(enabled=True, option=4, text="提议以公立学校作为折中。"),
                    dict(enabled=True, option=7, text="我们会看看我们能做什么。", default=True)])


def test_all_1153_law_names_match_including_nested_names_and_punctuation():
    for key, row in GD.laws.items():
        for name in row["name"].values():
            assert petitions.identify(f"士大夫请愿通过\x16{name}。") == key
    assert petitions.identify("The Landowners are petitioning for Anti‑Strike Laws to pass.") == LAW
    assert petitions.identify("行会制度或反罢工法") is None
    assert petitions.identify("这里没有法律名称。") is None


def test_targets_collects_valid_observations_without_inventing_a_law():
    journal = {"journal_entries": [petition(description="公立学校"), petition(active=False, status="重商主义"),
                                    dict(key="other", status="职业军队")]}
    event = request()
    assert petitions.targets(journal, [event]) == [(GROUP, LAW), (EDUCATION, SCHOOLS)]
    event["options"][1]["enabled"] = False
    assert petitions.targets(journal, [event]) == [(GROUP, LAW)]
    event["options"][-1]["desc"] = "军队会期望政府在未来五年内通过职业军队。"
    assert petitions.targets({}, [event]) == [("lawgroup_army_model", "law_professional_army")]
    assert not petitions.targets({}, [{"key": "other", "description": "反罢工法"}])


def test_qing_v4_petition_while_another_law_is_finishing():
    progress = dict(law="law_professional_army", success=.35, advance=.219, stall=.281,
                    phase="enactment_phase_1", progress=.612, setbacks=2)
    busy = bill(valid=False, why_not="大清已经在制定职业军队，当前的进度为61.2%")
    ev = request()
    w = view(options=[busy, bill(SCHOOLS)], law_enactment=progress)
    assert events.pick(ev, "CHI", w) == 7
    assert LAW in events.event_reason(w, ev, 7)
    actions = decisions(view(petition(), law_enactment=progress, options=[busy]))
    assert [d.kind for d in actions] == ["journal"]
    # Do not ignore a second, independent prerequisite.
    opt = replace(busy, why_not=busy.why_not + "；必须已发明劳工运动")
    assert events.pick(ev, "CHI", view(law_enactment=progress, options=[opt])) == 8


def test_accept_less_risky_compromise_if_the_original_is_underfunded():
    ev = request()
    ev["options"][1].update(text="Offer them Anti-Strike Laws as a compromise.")
    ev["options"][-1].update(text="We will see what we can do.",
                              desc="The Landowners expect the government to pass Public Schools within the next five years.")
    ev["options"][0].update(text="They must understand the present situation does not allow for this.")
    w = view(options=[bill(), bill(SCHOOLS)])
    assert events.pick(ev, "CHI", w) == 4
    assert "官僚" in events.event_reason(w, ev, 4)
    ev["options"][1]["desc"] = "支付国库 2亿"
    assert events.pick(ev, "CHI", w) == 8
    assert events.event_reason(w, dict(key="other", title="其他事件"), None) == "其他事件"


def test_action_cooldown_counts_against_the_term_before_acceptance():
    w = view(options=[bill(success=.40, advance=.30, debate=.20)])
    offer = request()
    month = w.date.year * 12 + w.date.month
    # At 90+ legitimacy a 40%/30% success and advance split projects 364 days.
    # A two-year block remains manageable. The longest backoff does not.
    assert events.pick(offer, "CHI", w, blocked={LAW: month + 24}) == 7
    blocked = {LAW: month + 48}
    assert events.pick(offer, "CHI", w, blocked=blocked) == 8
    assert petitions.assess(w, petition(), blocked)["expected_days"] == 364 + 1461
    assert "冷却" in events.event_reason(w, offer, 8, blocked=blocked)
    # Both interrupt and monthly event routes must pass the control memory
    # to the choice and its reason. An empty slot alone does not clear a ban.
    w = replace(w, events=[dict(offer, id=123)])
    for urgent in (True, False):
        result = plan.prepare(GD, w, Memory(blocked=blocked), urgent=urgent)
        selected, = result.approved
        assert selected.kind == "event" and selected.args == {"event_id": 123, "option": 8}
        assert "冷却" in selected.decision.why


@pytest.mark.parametrize("context", [
    dict(options=[]), dict(options=[bill(advance=None)]), dict(options=[bill(valid=False)]),
    dict(options=[bill(success=.01, advance=0, stall=0, debate=.99)]),
    dict(legitimacy=10), dict(money=1), dict(wars=[{"name": "war"}]),
    dict(current="law_right_to_associate"), dict(law_enactment={"law": "law_professional_army"}),
    dict(commitments=[dict(law=SCHOOLS, status="active")]),
])
def test_do_not_commit_with_inadequate_information_or_capacity(context):
    assert events.pick(request(), "CHI", view(**context)) == 8


def test_missing_translation_or_option_does_not_mean_acceptance():
    event = request()
    assert events.pick(event, "CHI", None) == 8
    event["description"] = ""
    event["options"][1]["enabled"] = False
    assert events.pick(event, "CHI", view()) == 8
    event["options"][0]["enabled"] = False
    assert events.pick(event, "CHI", view()) is None


def test_contradictory_compromise_and_error_placeholders_are_not_offers():
    ev = request()
    ev["description"] = "无法获取详细描述"
    ev["options"][1]["desc"] = "士大夫会期望政府在未来五年内通过反罢工法。"
    assert events.pick(ev, "CHI", view()) == 8
    assert not petitions.identify("\x01 failed to render law_anti_strike_laws")


def test_do_not_promise_a_bill_already_at_the_ordinary_stop_loss():
    progress = dict(law=LAW, success=.09, advance=.01, stall=.5, phase_number=2,
                    remaining_days=10, total_days=85, setbacks=2)
    w = view(petition(), law_enactment=progress)
    assert events.pick(request(), "CHI", w) == 8
    assert not decisions(w)


def test_resume_without_memory_starts_requested_law_and_requests_extension():
    entry = petition()
    w = view(entry)
    result = petitions.assess(w, entry)
    assert result["feasible"] and result["status"] == "pending" and result["law"] == LAW
    assert result["days_left"] == 239
    assert result["sponsor"] == "士大夫" and result["sponsor_clout"] == .48
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    items = decisions(w)
    assert [d.kind for d in items] == ["journal", "enact_law"]
    assert items[0].args == dict(entry=petitions.PETITION, button="申请延期", instance_id="42")
    assert items[1].key == LAW and items[1].args["law"] == LAW
    assert items[1].conflicts == ("legislation",)
    assert not decisions(view(entry, current=LAW))
    assert petitions.assess(view(entry, current=LAW), entry)["status"] == "completed"


def test_qing_journal_1851_real_checkpoint_odds_are_not_a_promise_of_success():
    # The branch had 938 days left. Its scoring heuristic rounded to 100%
    # despite a measured 63.3% chance to advance a stage at the first roll.
    entry = petition(instance_id="16803650", timeout_days="938")
    opt = bill(success=.633, advance=.336, stall=.029, debate=0)
    w = replace(view(entry, options=[opt, bill(SCHOOLS)], bureaucracy=5200), date=Date(1851, 1, 1))
    p = plan.prepare(GD, w, Memory())
    enacted, = [i for i in p.approved if i.kind == "enact_law"]
    assert enacted.key == LAW and not [i for i in p.approved if i.kind == "journal"]
    status = p.ledger["journal"]["entries"][0]["petition"]
    assert status["checkpoint"]["success"] == .633
    assert status["expected_days"] == 250 and status["policy_score"] > .999
    ordinary, = politics.candidates(w, [opt], None)
    for reason in (status["reason"], enacted.decision.why, ordinary.why):
        assert "检查点成功 63.3%" in reason and "有利事件 33.6%" in reason
        assert "100%" not in reason and "通过率" not in reason

    # A July event improved odds, but the observed bill was still at phase 2
    # in August. The next checkpoint moved out; completion was only seen later.
    eta = []
    for month, left, success, advance, remaining in ((7, 757, .643, .328, 19), (8, 726, .684, .29, 55)):
        active = petition(instance_id="16803650", timeout_days=str(left))
        progress = dict(law=LAW, phase_number=2, success=success, advance=advance, setbacks=0,
                        remaining_days=remaining, total_days=66)
        w = replace(view(active, options=[], law_enactment=progress), date=Date(1851, month, 1))
        info = petitions.assess(w, active)
        assert info["status"] == "enacting" and info["checkpoint"]["success"] == success
        assert not decisions(w)
        eta.append(info["expected_days"])
    assert eta[1] > eta[0]


def test_sponsor_departure_before_expiry_blocks_unfulfillable_promises():
    entry = petition(status="军队请愿通过反罢工法。")
    w = view(entry)
    info = petitions.assess(w, entry)
    assert info["sponsor"] == "军队" and not info["feasible"]
    assert not decisions(w)
    ev = dict(request(), title="军队向政府请愿")
    assert events.pick(ev, "CHI", w) == 8


def test_weekly_reply_then_monthly_ledger_preserve_the_same_obligation():
    before = replace(view(), events=[dict(request(), id=129)])
    reply = plan.prepare(GD, before, Memory(), urgent=True)
    assert [(i.kind, i.args["option"]) for i in reply.approved] == [("event", 7)]
    assert LAW in reply.approved[0].decision.why

    # A clean controller can rediscover the promise from the game's journal.
    # The ordinary legislative plan must not submit the same law a second time.
    after = plan.prepare(GD, view(petition()), Memory())
    assert [i.key for i in after.approved if i.kind == "enact_law"] == [LAW]
    assert not [i for i in after.rejected if i.candidate.key == LAW]
    row, = after.ledger["journal"]["entries"]
    assert row["petition"]["law"] == LAW
    assert {a["kind"] for a in row["actions"] if a["status"] == "approved"} == {"journal", "enact_law"}
    json.dumps(after.to_dict(), allow_nan=False)


def test_extension_requires_unique_available_button_and_timing_pressure():
    for props in ({"possible": False}, {"cooldown": True}, {"selected": True}, {"cost": 100}):
        entry = petition()
        entry["buttons"][1].update(props)
        assert [d.kind for d in decisions(view(entry))] == ["enact_law"]
    for value in ("", "0", "invalid", "1,200", None):
        assert [d.kind for d in decisions(view(petition(timeout_days=value)))] == ["enact_law"]
    entry = petition()
    entry["buttons"].append(entry["buttons"][1])
    assert [d.kind for d in decisions(view(entry))] == ["enact_law"]


def test_ambiguous_journal_entries_and_expired_promises_do_not_generate_writes():
    for entry in (petition(partial=True), petition(deadline="1835.12.31")):
        assert not decisions(view(entry))
    for uid in ("42", None):
        assert not decisions(view(petition(instance_id=uid), petition(instance_id=uid)))
    entry = petition(timeout_days=None, deadline="1836.4.1")
    assert petitions.assess(view(entry), entry)["days_left"] == 91
    assert [d.kind for d in decisions(view(entry))] == ["journal", "enact_law"]


def test_running_bill_never_repeated_and_only_delayed_when_time_is_short():
    entry = petition()
    progress = dict(law=LAW, success=.4, advance=.2, phase_number=2, remaining_days=15, total_days=65)
    w = view(entry, law_enactment=progress, options=[])
    assert petitions.assess(w, entry)["status"] == "enacting"
    assert not decisions(w)
    w = view(entry, law_enactment={**progress, "phase_number": 0}, options=[])
    assert [d.kind for d in decisions(w)] == ["journal"]
    assert not decisions(view(petition(timeout_days=1500)), blocked={LAW: 99999})


def test_only_one_law_gets_the_slot_and_no_new_cabinet_while_promised():
    later = petition(status="公立学校", timeout_days=1700)
    sooner = petition(key="je_government_petition_negotiation_version", timeout_days=400)
    w = view(later, sooner, bureaucracy=5200, options=[bill(), bill(SCHOOLS)])
    actions = coordinate(GD, w, derive(GD, w), decisions(w)).approved
    assert [(d.kind, d.key) for d in actions] == [("enact_law", LAW)]
    assert [i.cost.bureaucracy for i in decisions(w) if i.key == SCHOOLS] == [4171]
    assert not politics.reform(w, [bill(valid=False, why_not="立法成功概率高于0%", stance={"军队": 1})], None)


def test_unrelated_entries_and_off_route_laws_do_not_authorize_bills():
    assert not decisions(view(petition(key="other")))
    assert not decisions(view(petition(active=False)))
    s = forecast()
    s.laws[GROUP] = LawRow(GROUP, "law_guild_system", "", [])
    assert not politics.candidates(s, [bill("law_factory_councils")], None)
