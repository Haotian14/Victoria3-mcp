"""Regression coverage for the 1.15.3 Qing development loop."""
from agent import gamedata, observe
from agent.strategy import construction, decrees, industry, production, research
from agent.strategy.config import Decision, cfg, profile
from agent.strategy.facts import derive
from agent.strategy.intents import intent
from pipeline_support import prepare, world
from test_qing import forecast
from test_strategy import _row

GD = gamedata.get()


def test_research_prices_and_tech_tree_are_live():
    example = ["central_archives", "stock_exchange"]
    class Queue:
        def read_many(self, items):
            assert len(items) == 4 and all(t in s for t, s in zip(example, items[::2]))
            return ["15000", "100", "7500", "6500"]
    assert observe.technology_costs(Queue(), example) == {"central_archives": 14900, "stock_exchange": 1000}
    s = forecast(rank_name="未受认可的主要政权")
    s.laws["lawgroup_economic_system"] = observe.LawRow("lawgroup_economic_system", "law_traditionalism", "", [])
    extra = dict(researched={"international_trade", "centralization"})
    w = world(s, **extra)
    first = research.prioritize(GD, w, derive(GD, w))[0]
    assert first.args["tech"] == "central_archives"
    w = world(s, **extra, technology_costs={"central_archives": 40000, "stock_exchange": 3000})
    assert research.prioritize(GD, w, derive(GD, w))[0].args["tech"] == "stock_exchange"


def test_only_queue_a_single_successor_near_completion():
    s = forecast()
    s.researching = "stock_exchange"
    s.country["research_status"] = dict(progress_points=2500, cost_points=7500, minimum_weekly_progress=50)
    def queue():
        p = prepare(s, research_queue=[], researched={"centralization", "international_trade"})
        return [d.args["tech"] for d in p.approved if d.kind == "queue_research"]
    assert not queue()
    s.country["research_status"]["progress_points"] = 7100
    assert len(queue()) == 1 and s.researching not in queue()


def test_defense_overrides_a_peacetime_research_path_without_skipping_prereqs():
    s = forecast()
    w = world(s, wars=[{"name": "war"}], researched={"standing_army", "military_drill", "centralization"})
    d = research.prioritize(GD, w, derive(GD, w))[0]
    assert d.args["tech"] == "mandatory_service"
    assert set(GD.techs[d.args["tech"]]["requires"]) <= w.researched


def test_profile_references_known_technologies_laws_goods_and_methods():
    spec = profile(forecast())
    assert set(spec["tech_priority"]) <= GD.techs.keys()
    for group, law in spec["law_route"]:
        assert GD.laws[law]["group"] == group
    chains = cfg()["construction"]["supply_chains"]
    for good, building in chains["producers"].items():
        primary = GD.pmgs[GD.buildings[building]["pmgs"][0]]
        assert any(GD.pms[pm]["outputs"].get(good) for pm in primary["pms"])
    for key, methods in chains["upgrades"].items():
        assert set(methods) <= {pm for g in GD.buildings[key]["pmgs"] for pm in GD.pmgs[g]["pms"]}


def test_new_mine_only_when_a_working_client_and_inputs_exist():
    s = forecast()
    s.prices["coal"] = dict(price=30, base=30, buy=0, sell=0)
    key = "building_coal_mine"
    m = s.states[0].buildings
    m[key] = _row(key)
    m[construction.MINE] = _row(construction.MINE, 3)
    techs = {"shaft_mining"}
    def need():
        w = world(s, researched=techs)
        return industry.forecast(GD, w, techs, set(), derive(GD, w)).need
    assert key not in need()
    techs.add("atmospheric_engine")
    assert need()[key] == 1
    m[key].queued = 1
    assert key not in need()
    m[key].queued = 0
    s.prices["tools"]["sell"] = 0
    assert key not in need()


def test_administration_spends_paper_only_for_actual_gap_and_known_method():
    s = forecast(bureaucracy=400)
    s.prices["paper"] = dict(price=30, base=30, buy=900, sell=1000)
    key = construction.ADMIN
    for st in s.states:
        st.buildings[key] = _row(key, 5)
        st.buildings[key].current_pms = ("pm_horizontal_drawer_cabinets",)
    s.states[-1].tax_capacity_usage = 60
    s.states[-1].tax_capacity = 30
    s.states[-1].uncollected_tax_amount = 1200
    def plans(*techs):
        w = world(s, researched=set(techs))
        return production.administration_candidates(GD, w, derive(GD, w))
    assert not plans()
    changes = plans("central_archives")
    assert [d.args["state"] for d in changes] == [3, 1]
    assert intent(GD, world(s), changes[0], "行政", 1).cost.weekly == 1500
    s.prices["paper"]["buy"] = 1520
    assert not plans("central_archives")
    s.prices["paper"]["buy"] = 900
    s.country["bureaucracy"] = 500
    assert not plans("central_archives")


def test_pm_scan_visits_new_batch_and_does_not_exclude_either_group():
    s = forecast()
    for index in range(24):
        state = observe.StateRow(index, 100+index, str(index), 50, 10, 10, 1000000, 0)
        for k in ("building_logging_camp", "building_iron_mine"):
            state.buildings[k] = _row(k, 3)
        s.states.append(state)
    visited = {(st.id, k) for offset in range(4) for st, k, _ in production.scan_rows(GD, s, offset)}
    assert len(visited) == 48


def test_relief_can_use_last_authority_and_services_use_two_hundred():
    s = forecast(authority=140)
    s.states[0].famine = True
    assert [d.args["decree"] for d in decrees.candidates(s)] == ["紧急救济"]
    d = Decision("toggle_consumption_tax", dict(goods="services", on=True))
    assert intent(GD, world(s), d, "消费税", 1).cost.authority == 200


def test_story_choices_protect_country_identity_even_if_an_option_is_hidden():
    from agent.strategy import events
    for key, safe in (("heavenly.4", "我们会彻底碾碎他们！"), ("warlord_china_events.100", "我们必须挽救这种局面。")):
        options = [dict(enabled=True, option=0, default=True, text="改为其他国家，增加创新与教育"),
                   dict(enabled=True, option=4, text=safe)]
        event = dict(key=key, options=options)
        assert events.pick(event, "CHI", forecast(), 4) == 4
        options[-1]["enabled"] = False
        assert events.pick(event, "CHI", forecast(), 4) is None


def test_law_event_does_not_confuse_success_penalty_with_progress():
    from agent.strategy import events
    event = dict(key="generic_laws.2", options=[
        dict(enabled=True, option=0, default=True, text="通过法案", desc="立法成功率 −15%"),
        dict(enabled=True, option=2, text="继续辩论", desc="立法成功率 +5%")])
    assert events.pick(event, "CHI", forecast()) == 2
    event.update(key="generic_laws.3")
    event["options"].append(dict(enabled=True, option=3, text="这是打破僵局的绝佳机会。"))
    assert events.pick(event, "CHI", forecast()) == 3


def test_redemption_protects_peasants_and_respects_hidden_options():
    from agent.strategy import events
    opt = [dict(enabled=True, option=i, text=t, default=i==1) for i, t in enumerate(
           ("国家会出这笔钱。", "农奴必须自己出钱解放自己。", "你不能拥有一个人。"))]
    ev = dict(key="labor_rights.3", options=opt)
    weak = forecast(law_enactment=dict(success=.15, setbacks=1))
    assert events.pick(ev, "CHI", weak, 4) == 0
    strong = forecast(law_enactment=dict(success=.44, setbacks=0))
    assert events.pick(ev, "CHI", strong, 4) == 2
    opt[2]["enabled"] = False
    assert events.pick(ev, "CHI", strong, 4) == 0


def test_amendment_repeal_waits_for_readable_permission_and_peace():
    amend = dict(group="lawgroup_land_reform", name="私人赎回付款", can_repeal=True)
    def planned(row, wars):
        return [i for i in prepare(forecast(), amendments=[row], wars=wars).approved if i.kind=="repeal_amendment"]
    assert planned(amend, [])
    assert not planned(dict(amend, can_repeal=False), [])
    assert not planned(amend, [dict(name="War")])
    assert not planned(dict(amend, name="国家赎回付款"), [])


def test_army_and_cash_cannot_authorize_an_opium_war():
    from agent.strategy import events
    ev = dict(key="opium_wars.1", options=[
        dict(option=2, text="我们不能得罪大不列颠。", enabled=True),
        dict(option=5, text="我们得做点什么！", enabled=True)])
    def pick(regular, **changes):
        s = forecast(**changes)
        w = world(s, wars=(), plays=(), formations=[dict(name="army", tag="CHI", regular=regular, conscripts=900)])
        return events.pick(ev, "CHI", w, 5)
    assert pick(480) == 2
    assert pick(100) == 2
    assert pick(480, authority=100) == 2
    assert pick(480, money=1100000) == 2
    assert pick(480, balance=-5000) == 2


def test_ban_button_requires_explicit_continuation_of_an_existing_conflict(monkeypatch):
    from agent.strategy import operations
    def choices(key, button, possible=True):
        journal = dict(journal_entries=[dict(key=key, buttons=[dict(name=button, possible=possible)])])
        return list(operations.journal(world(forecast(opium_target=True), journal=journal)))
    assert not choices("je_opium_obsession", "禁止鸦片贸易")
    monkeypatch.setitem(profile(forecast()), "opium_war", "continue_resistance")
    assert choices("je_opium_obsession", "禁止鸦片贸易")[0].kind == "journal"
    assert not choices("je_opium_obsession", "解除鸦片禁令")
    assert not choices("other", "禁止鸦片贸易")
    assert not choices("je_opium_obsession", "禁止鸦片贸易", False)


def test_no_new_plant_when_existing_workshops_are_idle():
    s = forecast(rank_name="列强", army_size=450)
    key = "building_artillery_foundry"
    s.states[0].buildings[key] = _row(key, 1, employment=.01)
    s.prices["artillery"] = dict(price=30, buy=4, sell=5, base=70)
    s.prices["hardwood"] = s.prices["wood"]
    s.prices["copper"] = dict(price=30, buy=2, sell=10, base=30)
    w = world(s, researched={"gunsmithing", "artillery", "steelworking"})
    estimate = industry.forecast(GD, w, w.researched, set(), derive(GD, w))
    assert not estimate.ready[key] and key not in estimate.need
    assert not [d for d in construction.candidates(GD, w, w.researched, {}) if d.args["building"] == key]


def test_trade_commitment_compares_alternatives_in_same_group_and_partner_rank():
    from agent.strategy import politics
    s = forecast(rank=5)
    group = "lawgroup_trade_policy"
    s.laws[group] = observe.LawRow(group, "law_canton_system", "广州体制", [])
    options = [observe.LawOption(group, law, "", [], False, observe.CHANCE_REQUIREMENT, 0, 0, stall, 1-stall)
               for law, stall in (("law_mercantilism", .09), ("law_protectionism", 0))]
    assert politics.commitment_target(s, options, rank=7).key == "law_protectionism"
    blocked = {"treaty-law:law_protectionism": 22200}
    assert politics.commitment_target(s, options, blocked, rank=7).key == "law_mercantilism"
    assert politics.commitment_target(s, options, rank=5) is None


def test_full_cabinet_only_rotates_an_obstacle_after_successful_land_reform():
    from agent.strategy import politics
    s = forecast(legitimacy=100)
    group = "lawgroup_trade_policy"
    land = "lawgroup_land_reform"
    s.laws[group] = observe.LawRow(group, "law_canton_system", "广州体制", [])
    s.laws["lawgroup_distribution_of_power"] = observe.LawRow("lawgroup_distribution_of_power", "law_autocracy", "", [])
    s.igs = [observe.IGRow(0, "士大夫", .56, True, False), observe.IGRow(1, "乡村民众", .08, True, False),
             observe.IGRow(2, "小市民", .075, False, False)]
    options = [observe.LawOption(group, "law_protectionism", "", [], False, observe.CHANCE_REQUIREMENT,
                                 0, 0, 0, 1, {"小市民": 1})]
    assert not politics.reform(s, options, None, True, stall=18)
    s.laws[land] = observe.LawRow(land, "law_tenant_farmers", "佃农", [])
    assert not politics.reform(s, options, None, True, stall=2)
    assert politics.reform(s, options, None, True, stall=18).args["members"] == [0, 2]


def test_enactment_red_tape_cost_is_computed_at_the_current_national_scale():
    from agent.strategy import events
    event = dict(key="generic_laws.5", options=[
        dict(option=5, enabled=True, text="这盘根错节的法律体系真是该死！"),
        dict(option=2, enabled=True, text="至少摈弃一些繁文缛节吧。")])
    assert events.pick(event, "CHI", forecast(bureaucracy=4, bureaucracy_income=12000)) == 5
    assert events.pick(event, "CHI", forecast(bureaucracy=650, bureaucracy_income=12000)) == 2
