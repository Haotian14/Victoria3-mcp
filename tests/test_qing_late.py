"""Late-game policy regressions, including situations observed in qing-v4."""
import pytest

from agent import gamedata
from agent.memory import Memory
from agent.observe import IGRow, LawOption, LawRow
from agent.strategy import events, politics, research
from agent.strategy.config import profile
from agent.strategy.facts import derive, fragile_points, opens_institution, traditionalism_cost
from pipeline_support import prepare, world
from test_qing import forecast


GD = gamedata.get()
ECONOMY = "lawgroup_economic_system"


def law(group, key, **changes):
    args = dict(group=group, key=key, name=key, path=[], valid=True, why_not="",
                success=.45, advance=.35, stall=.10, debate=.10)
    return LawOption(**{**args, **changes})


def test_exhausted_research_targets_still_observe_cost_and_react_to_war():
    s = forecast()
    missing = {"rotary_valve_engine", "electrical_generation", "handcranked_machine_gun"}
    done = set(GD.techs) - missing
    steps = research.next_steps(GD, s, done)
    assert set(steps) == {"rotary_valve_engine", "handcranked_machine_gun"}
    for wars, expected in (([], "rotary_valve_engine"), ([{"name": "war"}], "handcranked_machine_gun")):
        w = world(s, researched=done, wars=wars, technology_costs=dict.fromkeys(steps, 12_500))
        items = research.prioritize(GD, w, derive(GD, w))
        assert items[0].args["tech"] == expected
        assert "12,500" in items[0].why
    s.researching = "rotary_valve_engine"
    assert set(research.next_steps(GD, s, done)) == {"electrical_generation", "handcranked_machine_gun"}


def test_full_research_tree_stays_reachable_from_a_fresh_profile():
    s = forecast()
    done = set()
    for _ in range(len(GD.techs)):
        w = world(s, researched=done)
        items = research.prioritize(GD, w, derive(GD, w))
        if not items:
            break
        key = items[0].args["tech"]
        assert key not in done and set(GD.techs[key]["requires"]) <= done
        done.add(key)
    expected = {k for k, v in GD.techs.items() if v.get("can_research", True)}
    assert done == expected - set(profile(s).get("tech_blacklist", ()))


def test_tech_candidates_never_skip_a_prerequisite_or_queue_after_completion(monkeypatch):
    s = forecast()
    done = set(GD.techs) - {"rotary_valve_engine", "electrical_generation", "sericulture"}
    assert [i.args["tech"] for i in research.candidates(GD, done, None, ["electrical_generation"])] == [
        "rotary_valve_engine"]
    monkeypatch.setitem(profile(s), "tech_blacklist", ["rotary_valve_engine"])
    assert not research.next_steps(GD, s, done)
    assert not [a for a in prepare(s, researched=done).approved if a.kind == "research"]
    w = world(s, researched=set(GD.techs))
    assert research.prioritize(GD, w, derive(GD, w)) == []


def test_last_priority_cooldown_keeps_an_accessible_backup(monkeypatch):
    s = forecast()
    monkeypatch.setitem(profile(s), "tech_priority", ["stock_exchange"])
    memory = Memory(blocked={"research:stock_exchange": s.date.year * 12 + s.date.month + 1})
    p = prepare(s, memory, researched={"international_trade"})
    item, = [i for i in p.approved if i.kind == "research"]
    assert item.args["tech"] != "stock_exchange"
    assert set(GD.techs[item.args["tech"]]["requires"]) <= {"international_trade"}


def test_defer_indirect_boxer_trigger_only_while_unity_is_critical(monkeypatch):
    s = forecast(fragile_unity=1)
    monkeypatch.setitem(profile(s)["research"], "critical_unity_defer", ["pan-nationalism"])
    done = set(GD.techs) - {"pan-nationalism", "corporatism", "telephone"}
    w = world(s, researched=done)
    assert [d.args["tech"] for d in research.prioritize(GD, w, derive(GD, w))] == ["telephone"]
    w = world(s, researched=done | {"pan-nationalism"})
    assert research.prioritize(GD, w, derive(GD, w))[0].args["tech"] == "corporatism"
    s.country["fragile_unity"] = 2
    w = world(s, researched=done)
    assert research.prioritize(GD, w, derive(GD, w))[0].args["tech"] == "pan-nationalism"


def test_underfunded_exit_from_traditionalism_does_not_block_a_cheaper_reform():
    # qing-v4, 1853.2.1: 44 months without legislation. A statistically
    # passable economic bill is still unaffordable without the bureaucracy.
    s = forecast(bureaucracy=1223.4, bureaucracy_income=14416.77, institutions=0,
                 institution_level_cost=-4171, legitimacy=100)
    s.laws[ECONOMY] = LawRow(ECONOMY, "law_traditionalism", "", [])
    group = "lawgroup_labour_associations"
    s.laws[group] = LawRow(group, "law_guild_system", "", [])
    s.igs = [IGRow(0, "士大夫", .50, True, False), IGRow(1, "军队", .20, False, False)]
    economy = law(ECONOMY, "law_interventionism")
    labor = law(group, "law_anti_strike_laws", valid=False, why_not="立法成功概率高于0%",
                success=0, advance=0, stall=.05, debate=.95, stance={"军队": 1})
    p = prepare(s, options=[economy, labor])
    assert p.facts.bureaucracy_target == pytest.approx(500 + (14416.77 - 1223.4) / 3)
    assert [a.args["members"] for a in p.approved if a.kind == "reform_government"] == [[0, 1]]
    assert not [a for a in p.approved if a.kind == "enact_law"]
    s.country.update(bureaucracy=5000, bureaucracy_income=18000)
    assert [a.args["law"] for a in prepare(s, options=[economy, labor]).approved
            if a.kind == "enact_law"] == ["law_interventionism"]


@pytest.mark.parametrize("current,target", [
    ("law_no_social_security", "law_old_age_pension"),
    ("law_no_workers_rights", "law_regulatory_bodies"),
    ("law_no_schools", "law_public_schools"),
])
def test_keep_bureaucracy_target_during_enactment_even_without_alternatives(current, target):
    group = GD.laws[target]["group"]
    s = forecast(bureaucracy=4500, institution_level_cost=-4171)
    s.laws[group] = LawRow(group, current, "", [])
    opt = law(group, target)
    assert opens_institution(s, opt) and politics.institution_block(s, opt)
    s.country.update(bureaucracy=5000, law_enactment={"law": target})
    assert not politics.institution_block(s, opt)
    assert derive(GD, world(s)).bureaucracy_target == 4671
    s.laws[group] = LawRow(group, target, "", [])
    assert derive(GD, world(s)).bureaucracy_target == 500


def test_new_institution_does_not_consume_a_viable_economic_reform_reserve():
    s = forecast(bureaucracy=5500, bureaucracy_income=22000, institutions=-4200,
                 institution_level_cost=-4200)
    s.laws[ECONOMY] = LawRow(ECONOMY, "law_traditionalism", "", [])
    group = "lawgroup_policing"
    s.laws[group] = LawRow(group, "law_no_police", "", [])
    police, reform = law(group, "law_dedicated_police"), law(ECONOMY, "law_interventionism")
    assert traditionalism_cost(s) == 4100
    assert not politics.institution_block(world(s, options=[police]), police)
    w = world(s, options=[police, reform])
    assert politics.institution_block(w, police)
    assert not politics.institution_block(w, reform)
    s.laws[ECONOMY] = LawRow(ECONOMY, "law_interventionism", "", [])
    assert traditionalism_cost(s) == 0


def test_protect_freedom_of_association_and_the_last_two_unity_points():
    s = forecast()
    group = "lawgroup_labour_associations"
    s.laws[group] = LawRow(group, "law_right_to_associate", "", [])
    assert not politics.forward_only(s, group, "law_anti_strike_laws")
    targets = [("lawgroup_governance_principles", "law_parliamentary_republic"),
               ("lawgroup_distribution_of_power", "law_census_voting")]
    assert politics.guard_fragile_unity(targets, 2) == targets[1:]
    assert not politics.guard_fragile_unity(targets, 1)


@pytest.mark.parametrize("raw", [None, "?", "", "nan", "inf", "0.80", True])
def test_unreadable_unity_uses_only_live_country_points(raw):
    entry = dict(key="je_warlord_china", progress_value=raw,
                 bars=[dict(name="Fragile Unity", value=raw)])
    journal = dict(journal_entries=[entry])
    assert fragile_points(journal) is None
    assert fragile_points(journal, {"tag": "CHI", "fragile_unity": 3}) == 3
    assert fragile_points({}, {"tag": "PRU", "fragile_unity": 0}) is None
    entry["progress_value"] = 0
    assert fragile_points(journal, {"tag": "CHI", "fragile_unity": 3}) == 0


def test_1153_mission_choices_respect_alternative_order_and_visibility():
    event = dict(key="CHI_missionaries.2", options=[
        dict(option=0, enabled=True, text="开放该省，有限度地允许通行。"),
        dict(option=4, enabled=True, text="执行我国“禁止师巫邪术”律的第六条例。")])
    assert events.pick(event, "CHI", forecast()) == 4
    event["options"][1]["enabled"] = False
    assert events.pick(event, "CHI", forecast()) == 0


def test_real_play_as_effects_override_rewards_and_profile_choice(monkeypatch):
    s = forecast()
    monkeypatch.setitem(profile(s), "event_choices", {"test.1": {"match": ["优先", "备选"]}})
    options = [dict(enabled=True, option=9, text="备选"),
               dict(enabled=True, option=7, text="优先")]
    ev = dict(key="TEST.1", options=options)
    assert events.pick(ev, "CHI", s) == 7
    for desc in ("增加创新；将玩家控制的国家从大清改为太平天国",
                 "Change player's actively controlled country from Qing to China"):
        options[1]["desc"] = desc
        assert events.pick(ev, "CHI", s) == 9


def test_legislative_rewrite_only_if_a_setback_is_affordable():
    ev = dict(key="generic_laws.8", options=[
        dict(enabled=True, option=1, text="都怪这个议案考虑不周！", default=True),
        dict(enabled=True, option=3, text="他必须为这次挫折负责。"),
        dict(enabled=True, option=7, text="废除当前草案，并公开重写。")])
    for setbacks, expected in ((None, 3), (1, 7), (2, 3)):
        s = forecast(law_enactment=dict(success=.12, setbacks=setbacks))
        assert events.pick(ev, "CHI", s) == expected


def test_event_prices_split_lump_sum_from_recurring_bills():
    opt = {"desc": "支付国库 32.5万；每周支出 £2K；持续 3 个月"}
    assert events.option_cost(opt) == (325_000, 2_000)
    assert not events.fiscal_option_allowed({"desc": "花费国库 2亿"}, forecast())
    assert events.option_cost({"desc": "pay £4,000 for 6 months"}) == (4000, 0)
