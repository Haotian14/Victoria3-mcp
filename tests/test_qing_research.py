"""Replays of research and law previews seen in the Qing campaigns."""
from dataclasses import replace

import pytest

from agent import gamedata, observe
from agent.bridge import FIELD_ERROR, IGS
from agent.memory import Memory
from agent.observe import IGRow, LawOption, LawRow
from agent.strategy import plan, politics, research
from agent.strategy.facts import derive
from pipeline_support import world
from test_qing import forecast


GD = gamedata.get()
POWER = "lawgroup_distribution_of_power"


def research_view():
    # qing-peace, 1839.6.3. The queued successor was quoted at 27,500.
    # Other unrecorded prices use only the era and game-defined penalty.
    s = forecast(bureaucracy=-131.65, innovation=55.13, innovation_cap=80,
                 rank_name="未受认可的主要政权", rank=5, literacy=.21, sol=8.1,
                 research_status=dict(technology="romanticism", progress_points=7003.008,
                                      cost_points=7500, minimum_weekly_progress=73.738))
    s.researching = "romanticism"
    s.laws = {g: LawRow(g, key, "", []) for g, key in [
        ("lawgroup_land_reform", "law_tenant_farmers"), ("lawgroup_trade_policy", "law_canton_system"),
        ("lawgroup_economic_system", "law_traditionalism"), ("lawgroup_education_system", "law_no_schools")]}
    s.prices = {key: dict(price=p, base=b, buy=buy, sell=sell) for key, p, b, buy, sell in (
        ("grain", 17.23, 20, 18601.3, 22034.6), ("iron", 33.72, 40, 196.7, 237.9),
        ("coal", 52.5, 30, 31, 14), ("tools", 44.22, 40, 478.5, 419.5),
        ("paper", 31.93, 30, 2710.2, 2495.2), ("wood", 28.28, 20, 15710.8, 10119.8))}
    done = set(("academia admiralty artillery centralization democracy distillation drydocks enclosure "
                "gunsmithing international_relations international_trade law_enforcement manufacturies "
                "military_drill navigation prospecting rationalism sericulture shaft_mining standing_army "
                "steelworking stock_exchange tech_bureaucracy urban_planning urbanization").split())
    steps = research.next_steps(GD, s, done)
    costs = {k: 7500 if GD.techs[k]["era"] == "era_1" else
             15000 if GD.techs[k]["category"] == "production" else 27500 for k in steps}
    costs["empiricism"] = 5000  # 2,500 points already received from dt_society_events.3
    return world(s, researched=done, technology_costs=costs, research_queue=[])


def ranked(w):
    return research.prioritize(GD, w, derive(GD, w))


def test_costly_archives_can_wait_for_an_affordable_society_technology():
    w = research_view()
    choices = ranked(w)
    assert choices[0].args["tech"] == "empiricism"
    assert "2,500" in choices[0].why
    archive = next(d for d in choices if d.args["tech"] == "central_archives")
    assert "27,500" in archive.why and "25,000" in archive.why
    # A near-ready modernizer unlock still wins with earlier techs outstanding.
    cheaper = replace(w, technology_costs={**w.technology_costs, "central_archives": 13_000})
    assert ranked(cheaper)[0].args["tech"] == "central_archives"


def test_spreading_technology_near_completion_yields_the_slot():
    w = research_view()
    w = replace(w, technology_costs={**w.technology_costs, "empiricism": 750})
    assert ranked(w)[0].args["tech"] == "empiricism"
    w = replace(w, technology_spread={"empiricism": 15.298})
    assert ranked(w)[0].args["tech"] != "empiricism"
    assert any(d.args["tech"] == "empiricism" for d in ranked(w))


def voting_option():
    # qing-journal, 1852.11. The pre-enactment 22% stall estimate increased
    # to 53.5% on the following monthly read with the bill still at stage 0.
    s = forecast(legitimacy=100, bureaucracy=144)
    s.laws[POWER] = LawRow(POWER, "law_autocracy", "独裁制", [])
    s.igs = [IGRow(0, "士大夫", .642, True, False, 13), IGRow(1, "文人", .128, True, False, 4),
             IGRow(2, "乡村民众", .06, False, False, 7)]
    opt = LawOption(POWER, "law_census_voting", "资格性选举制", [], True, "",
                    .128, .036, .22, .616, {"士大夫": -1, "文人": 1, "乡村民众": -1})
    return s, opt


def test_census_risk_uses_measured_opposition_and_recovers_with_support():
    s, opt = voting_option()
    assert .36 < politics.pass_chance(opt) < .37
    # Live approval fell to 3. Use it as the simulated projected reading.
    risk = replace(opt, projected_approval={"士大夫": 3})
    assert not politics.candidates(s, [risk], None)
    assert politics.candidates(s, [opt], None)  # no invented pressure from missing fields
    strong = replace(risk, success=.43, advance=.32, stall=.22, debate=.03)
    assert politics.candidates(s, [strong], None)
    assert risk.stall == .22 and risk.advance == .036


def test_coalition_preview_applies_the_same_enactment_pressure():
    s, opt = voting_option()
    s.igs[1].in_gov = False
    opt = replace(opt, valid=False, why_not=observe.CHANCE_REQUIREMENT, success=0, advance=0, debate=.78)
    assert politics.reform(s, [opt], None)
    assert politics.reform(s, [replace(opt, projected_approval={"士大夫": 3})], None) is None


def test_passive_spread_omits_active_research_and_unknown_getters():
    class Readings:
        def read_many(self, fields):
            assert len(fields) == 4 and all("atmospheric_engine" not in f for f in fields)
            assert all("GetMinWeeklyTechnologyProgressForTech" in f for f in fields)
            return ["15.298", "0.000", FIELD_ERROR + "unsupported", None]
    choices = ["line_infantry", "atmospheric_engine", "mechanical_tools", "railways", "empiricism"]
    assert observe.technology_spread(Readings(), choices, "atmospheric_engine") == {
        "line_infantry": 15.298, "mechanical_tools": 0.0}


def test_only_observed_future_premiums_count_once_and_never_across_categories():
    w = research_view()
    steps = ["empiricism", "central_archives", "corporate_charters"]
    factors = research._cost_factors(GD, w, steps)
    assert factors["empiricism"][0] == 1.5  # 5k remaining less a single 2.5k surcharge
    assert research._cost_factors(GD, w, ["empiricism", "atmospheric_engine"])["empiricism"][0] == 1.2
    w = replace(w, technology_costs={"empiricism": 5000, "central_archives": 10_000})
    assert research._cost_factors(GD, w, steps)["empiricism"][0] == 1.2
    assert research._surcharge(GD, "stock_exchange", "steel_frame_buildings") == 6_250


def test_era_pricing_remains_sensitive_above_old_cap_and_no_queue_when_not_due():
    w = research_view()
    def score(points):
        changed = replace(w, technology_costs={**w.technology_costs, "central_archives": points})
        return next(d.score for d in ranked(changed) if d.args["tech"] == "central_archives")
    assert score(40_000) < score(27_500) < score(20_000)
    assert not ranked(replace(w, research_queue=["empiricism"]))
    status = {**w.country["research_status"], "progress_points": 50}
    assert not ranked(replace(w, country={**w.country, "research_status": status}))


def test_administrative_cost_changes_unlock_value_but_not_political_readiness():
    w = research_view()
    group = "lawgroup_economic_system"
    opt = LawOption(group, "law_interventionism", "", [], True, "", .633, .31, .056, 0)
    assert politics.practical_reform(w, opt)
    assert not politics.practical_reform(w, replace(opt, valid=False))
    assert politics.institution_block(w, opt)
    assert not politics.candidates(w, [opt], None)


def test_live_enactment_approval_readings_remain_separate_from_stance():
    class Readings:
        def read_many(self, fields, path):
            assert fields == observe.CHANCE_FIELDS
            return ["1", "", ".128", ".036", ".22", ".616"]

        def rows(self, name, fields, path):
            if name == observe.LAW_ALTERNATIVES:
                return [["资格性选举制"]]
            assert name == IGS
            assert "GetApprovalValueIfEnacted" in fields[3]
            assert "WillRadicalizeIfEnacted" in fields[4]
            # The first group returned -2 / 0 on the 1.15.3 live query.
            return [["士大夫", "0", "1", "-2", "0"],
                    ["文人", "1", "0", FIELD_ERROR, FIELD_ERROR],
                    ["军队", "0", "1", "-11", "1"], ["小市民", "1", "0"]]
    s, opt = voting_option()
    fresh, = observe.law_options(Readings(), s.laws, [(POWER, opt.key)])
    assert fresh.projected_approval == {"士大夫": -2, "军队": -11}
    assert fresh.radicalizers == ("军队",)
    assert fresh.stance == {"士大夫": -1, "文人": 1, "军队": -1, "小市民": 1}


def test_only_explicit_radicalization_of_powerful_group_blocks_a_promising_vote():
    s, opt = voting_option()
    s.igs[0].approval = 8
    strong = replace(opt, success=.46, advance=.30, stall=.22, debate=.02, projected_approval={"士大夫": -2})
    assert politics.candidates(s, [strong], None)
    danger = replace(strong, radicalizers=("士大夫",))
    assert not politics.candidates(s, [danger], None)
    assert danger.key not in politics.policy_laws(world(s, options=[danger]))
    assert politics.candidates(s, [replace(strong, radicalizers=("乡村民众",))], None)


def test_wealth_franchise_is_a_backup_when_census_suffrage_is_blocked():
    s, census = voting_option()
    wealth = replace(census, key="law_wealth_voting", name="财产投票", success=.6, advance=.3,
                     stall=.1, debate=0)
    assert [d.args["law"] for d in politics.candidates(s, [wealth, census], None)] == [
        "law_census_voting", "law_wealth_voting"]
    w = world(s, options=[wealth, census])
    blocked = Memory(blocked={"law_census_voting": s.date.year * 12 + s.date.month + 3})
    p = plan.prepare(GD, w, blocked)
    assert [d.args["law"] for d in p.approved if d.kind == "enact_law"] == [wealth.key]
    weak = replace(census, projected_approval={"士大夫": -2})
    assert [d.args["law"] for d in politics.candidates(s, [weak, wealth], None)] == [wealth.key]


@pytest.mark.parametrize("current", ["law_census_voting", "law_universal_suffrage", "law_labour_suffrage",
                                    "law_single_party_state", "law_landed_voting"])
def test_secondary_franchise_never_replaces_existing_elections(current):
    s, opt = voting_option()
    s.laws[POWER] = LawRow(POWER, current, "", [])
    assert not politics.forward_only(s, POWER, "law_wealth_voting")
    assert not politics.candidates(s, [replace(opt, key="law_wealth_voting")], None)
