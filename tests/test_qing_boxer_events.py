"""1.15.3 localized event effects and the 1900/1905 Qing campaign regressions."""
from dataclasses import replace

import pytest

from agent import gamedata
from agent.memory import Memory
from agent.observe import InstitutionRow, LawRow
from agent.strategy import events, plan, qing
from pipeline_support import world
from test_qing import forecast


GD = gamedata.get()


def option(i, text, desc="", enabled=True, default=False):
    return dict(option=i, text=text, desc=desc, enabled=enabled, default=default)


def event(key, *options):
    return dict(id=-201326398, key=key, title=key, options=options)


def country(labor="law_no_workers_rights", slavery="law_slavery_banned", **changes):
    base = dict(authority=-21.25, bureaucracy=2393.87, institution_level_cost=-4813, conflict=False,
                money=40_131_618, income=1_258_132, expenses=1_259_987, balance=-1855, legitimacy=2,
                population=450_000_000, radicals=115_000_000, fragile_unity=5)
    s = forecast(**{**base, **changes})
    s.name = "大清"
    for law in (labor, slavery, "law_no_social_security"):
        group = GD.laws[law]["group"]
        s.laws[group] = LawRow(group, law, GD.name("laws", law), [])
    s.institution_details = {}
    return world(s, wars=(), plays=())


def revolution():
    return event("communism.1",
                 option(2, "提高劳动工资以与劳动力价值相适。", "立即制定工资补贴", default=True),
                 option(5, "保障工人更好的条件。", "立即制定监管机构"),
                 option(7, "我们决不投降！", "上层人口转为效忠派"))


def test_qing_1905_wage_shortcut_does_not_escape_the_budget_and_institution_guard():
    e, w = revolution(), country()
    assert events.pick(e, "CHI", w) == 7
    reason = events.event_reason(w, e, 7)
    assert all(s in reason for s in ("工资补贴", "行政", "2,394", "33%"))
    p = plan.prepare(GD, replace(w, events=[e]), Memory(), urgent=True)
    assert [i.args["option"] for i in p.approved] == [7]
    assert all(i.kind == "event" for i in p.approved)
    assert "持续转移支付" in p.approved[0].decision.why


def test_legitimate_affordable_regulatory_bodies_are_distinct_from_welfare_transfers():
    w = country(bureaucracy=7500, legitimacy=90, balance=90000)
    e = revolution()
    assert events.pick(e, "CHI", w) == 5
    assert "监管机构" in events.event_reason(w, e, 5)
    changing = InstitutionRow("教育", 1, 2, 5, .2, 0)
    assert events.pick(e, "CHI", replace(w, institution_details={"教育": changing})) == 7
    assert events.pick(e, "CHI", replace(w, institution_details=None)) == 7
    assert events.pick(e, "CHI", replace(w, wars=[{"name": "active war"}])) == 7
    assert events.pick(e, "CHI", replace(w, laws={})) == 7
    assert events.pick(e, "CHI", replace(w, country={**w.country, "law_enactment": {"law": "law_worker_protections"}})) == 7
    assert events.pick(e, "CHI", country(labor="law_worker_protections", bureaucracy=9000,
                                        legitimacy=90, balance=90000)) == 7


def test_emancipation_requires_matching_existing_law_and_visible_option():
    w = country(slavery="law_legacy_slavery")
    e = event("communism.1", option(33, "Offer greater wages for their labor."),
              option(21, "We will not capitulate!"), option(91, "Put the last slavers out of their misery."))
    assert events.pick(e, "CHI", w) == 91
    assert events.pick(e, "CHI", country()) == 21
    assert events.pick(e, "CHI", country(slavery="law_debt_slavery", conflict=True)) == 21
    e["options"][-1]["enabled"] = False
    assert events.pick(e, "CHI", w) == 21


@pytest.mark.parametrize("bad", ["disabled", "ambiguous", "duplicate_index", "contradiction", "unseen"])
def test_expensive_or_unrecognized_choices_never_fall_back_to_default(bad):
    e = revolution()
    other = list(e["options"])
    if bad == "disabled":
        other[-1]["enabled"] = False
    elif bad == "ambiguous":
        other.append(option(0, "We will not capitulate!"))
    elif bad == "duplicate_index":
        other[0]["option"] = other[-1]["option"]
    elif bad == "contradiction":
        other[-1]["desc"] = "立即制定工资补贴"
    elif bad == "unseen":
        other[-1]["text"] = "No visible effects"
    e["options"] = other
    assert events.pick(e, "CHI", country()) is None


def test_boxer_initial_and_timeout_options_prioritize_peace_and_preserve_the_regime():
    w = country()
    start = event("boxer_rebellion_events.1", option(77, "扶清灭洋！", default=True),
                  option(3, "盲从愚妄，终亦泯然愚妄也。"))
    assert events.pick(start, "CHI", w) == 3
    assert "−100" in events.event_reason(w, start, 3)
    timeout = event("boxer_rebellion_events.3", option(1, "北京驻军叛乱，攻打紫禁城。", default=True),
                    option(9, "这些屈辱会结束吗？"))
    assert events.pick(timeout, "CHI", w) == 9
    assert "扣一点统一" in events.event_reason(w, timeout, 9)
    assert events.pick(timeout, "CHI", country(fragile_unity=1)) is None
    timeout["options"][1]["enabled"] = False
    assert events.pick(timeout, "CHI", w) is None


def test_localized_boxer_options_reject_conflicting_tooltips_and_unavailable_concession():
    w = country()
    e = event("boxer_rebellion_events.1", option(1, "Revive the Qing! Destroy the foreigner!"),
              option(5, "These fanatics would spell our doom.", "Relations with foreign powers −100"))
    assert events.pick(e, "CHI", w) is None
    e["options"][1]["desc"] = "Relations +20"
    assert events.pick(e, "CHI", w) == 5
    e["options"][1]["enabled"] = False
    assert events.pick(e, "CHI", w) is None
    victory = event("boxer_rebellion_events.2", option(1, "皇帝万岁万万岁！"), option(3, "大清万岁万万岁！"))
    assert events.pick(victory, "CHI", w) == 3
    legacy = event("opium_wars.1", option(2, "我们得做点什么。"), option(8, "我们不能得罪大不列颠。"))
    assert events.pick(legacy, "CHI", w) == 8


def test_national_share_is_an_optional_research_warning_not_a_cultural_measurement():
    w = country(population=100, radicals=10)
    assert qing.defer_pan_nationalism(w)
    assert not qing.defer_pan_nationalism(country(population=100, radicals=9))
    assert not qing.defer_pan_nationalism(country(population=None))
    assert not qing.defer_pan_nationalism(country(tag="FRA"))
    assert not qing.defer_pan_nationalism(replace(w, research_queue=["pan-nationalism"]))
    assert not qing.defer_pan_nationalism(replace(w, researched={"pan-nationalism"}))
    assert not qing.defer_pan_nationalism(replace(w, journal_keys={"je_boxer_rebellion"}))
