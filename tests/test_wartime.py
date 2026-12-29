"""Regression scenarios from the 1.15.3 Qing campaign, using offline readings."""

import pytest

from agent.actions import Actions, ActionStatus, ARMIES, WARS, STATES, TREATIES
from agent.bridge import GameError
from agent.coverage import Coverage
from agent.strategy import defense, diplomacy, qing
from agent.strategy.config import profile
from pipeline_support import world
from test_defense import LAND, WAR, mobilized, setting, unit
from test_qing import forecast


def deployments(landings, formations):
    w = setting(wars=[dict(WAR, peace_offered=False)], invasions=landings, formations=formations)
    return [d.args for d in defense.responses(w, urgent=True) if d.kind == "defend_invasion"]


def test_a_small_marching_force_does_not_block_every_reinforcement():
    raid = dict(LAND, state="广东东部", defenders=["A"], assigned=["A", "B"],
                attacking_units=90, defending_units=100, eligible=["A", "B", "C"])
    units = [mobilized("A", regular=100), mobilized("B", regular=40, traveling=True),
             mobilized("C", regular=40)]
    # A is in two lists. B is still marching. One more army is needed.
    order, = deployments([raid], units)
    assert order == dict(war="war", state="广东东部", invader="GBR", name="C", roster=["A"])
    # Only once the total covers twice the enemy strength is C held back.
    units[1]["regular"] = 80
    assert not deployments([raid], units)


def test_early_assignments_do_not_count_as_arriving_without_a_match():
    raid = dict(LAND, defenders=[], assigned=["A"], attacking_units=30, eligible=["one"])
    units = [mobilized("A", regular=120, traveling=False), mobilized()]
    assert deployments([raid], units)[0]["name"] == "one"
    units[0].update(invasion=True, target=raid["state"], invader=raid["invader"])
    assert not deployments([raid], units)


@pytest.mark.parametrize("field", ["traveling", "invasion", "in_battle", "at_front"])
def test_never_steal_a_unit_from_another_mission(field):
    assert not deployments([LAND], [mobilized(**{field: True})])
    assert deployments([LAND], [mobilized(**{field: None})])


def test_reserve_the_only_available_unit_for_the_exposed_landing():
    holding = dict(LAND, state="A", attacking_units=45, defending_units=95)
    at_risk = dict(LAND, state="B", attacking_units=120, defending_units=0)
    assert deployments([holding, at_risk], [mobilized()])[0]["state"] == "B"
    assert deployments([at_risk, holding], [mobilized()])[0]["state"] == "B"
    assert not deployments([dict(holding, defending_units=120)], [mobilized()])


def test_do_not_abandon_a_landing_to_retake_a_different_state():
    cmd = lambda name: dict(name="commander" + name, formation=name, current="", pending="",
                            choices={"防御前线": 0, "推进前线": 1})
    w = world(forecast(opium_target=True), plays=[], wars=[dict(WAR, targeted=True, hostile_port=True)],
              formations=[mobilized("A"), mobilized("B")], invasions=[dict(LAND, defenders=["A"])],
              commanders=[cmd("A"), cmd("B")])
    orders = {d.args["formation"]: d.args["order"] for d in defense.responses(w)
              if d.kind == "commander_order"}
    assert orders == {"A": "防御前线", "B": "推进前线"}
    assert not any(d.kind == "white_peace" for d in defense.responses(w))


@pytest.mark.parametrize("name", ["Revolution in China", "Secession in China", "太平天国起义"])
def test_country_exceptions_preserve_common_internal_war_rules(name):
    assert defense.peace_command(dict(WAR, name=name), "CHI", defense.config(setting())) is None


def test_defender_can_seek_verified_status_quo_while_support_is_high():
    offer = dict(WAR, support=90, peace_offered=False, white_draft=False, would_white=True)
    spec = defense.config(setting())
    assert defense.peace_command(offer, "CHI", spec) is None
    assert defense.peace_command(dict(offer, targeted=True), "CHI", spec) == "SetWhitePeace"
    assert defense.peace_command(dict(offer, stalemate=True), "CHI", spec) == "SetWhitePeace"
    assert not defense.peace_command(dict(offer, stalemate=True, hostile_port=True), "CHI", spec)
    assert not defense.peace_command(dict(offer, targeted=True, settlement_error="missing"), "CHI", spec)


class WarReadings:
    """The war list reported no losses in 1837 even after a port changed hands."""

    pressed = "0"
    host = None
    proposer = "GBR"

    def read(self, field):
        return "CHI"

    def read_many(self, fields, path):
        return [self.proposer, "1", "0"]

    def rows(self, name, fields, path=None):
        if name == WARS:
            return [["大不列颠-大清战争", "1", "1", "64.3", "1", "1", "0", "0", "0", "1", "0", "1", "0"]]
        if name == "War.AccessAttackers":
            assert fields[0] == "WarParticipant.GetCountry.GetTagName"
            return [["GBR", "50", "1"], ["BIC", "30", "0"]]
        if name == "War.AccessDefenders":
            return [["CHI", "64.3", "1"], ["KOR", "50", "0"]]
        if name == "War.GetAttackersWarGoals":
            assert fields[-1].startswith("WarGoal.IsPressedInShownPeaceDeal(")
            return [["香港条约港", "CHI", "0", self.pressed]]
        if name == "War.GetDefendersWarGoals":
            return []
        raise AssertionError(name)

    def ports(self, country, **kwargs):
        if country == self.host:
            return [dict(name="香港", state="广东东部", owner=country)]
        return []


@pytest.mark.parametrize("host,proposer,pressed,accept", [
    ("GBR", "GBR", "0", False), ("BIC", "GBR", "0", False),
    (None, "KOR", "0", False), (None, "GBR", "1", False),
    (None, "GBR", "\x01missing", False), (None, "GBR", "0", True),
])
def test_verify_all_enemies_and_the_active_offer(host, proposer, pressed, accept):
    readings = WarReadings()
    readings.host, readings.proposer, readings.pressed = host, proposer, pressed
    actions = Actions(readings)
    actions.treaty_ports = readings.ports
    actions.investment_rights = lambda: []
    war, = actions.wars()
    assert war["no_losses"] is True
    assert war["settlement_clear"] is accept
    assert bool(war.get("settlement_error")) is not accept
    assert (defense.peace_command(war, "CHI", defense.config(setting())) == "accept") is accept


def test_missing_secondary_tag_still_reports_confirmed_port_and_keeps_war_playable():
    readings = WarReadings()
    readings.host = "GBR"
    def ports(tag, **kwargs):
        if tag == "BIC":
            raise ValueError("unavailable")
        return readings.ports(tag)
    actions = Actions(readings)
    actions.treaty_ports = ports
    actions.investment_rights = lambda: []
    war, = actions.wars()
    assert not war["settlement_clear"] and war["hostile_port"]
    assert war["treaty_ports"]["GBR"][0]["name"] == "香港"
    assert any(d.kind == "mobilize" for d in defense.responses(setting(wars=[war])))


def test_port_matches_the_region_even_when_the_state_has_a_different_name():
    class States:
        def rows(self, name, *args):
            if name == "Country.AccessStates":
                return [["55", "香港", "1"], ["56", "other", "\x01missing"]]
            return [["55", "广东东部"], ["55", "广东另一部分"]]
    actions = Actions(States())
    actions.country_ref = lambda tag: tag
    port, = actions.treaty_ports("GBR")
    assert port["owner"] == "GBR" and port["name"] == "香港" and port["region"] == "55"


class Coalition(WarReadings):
    """1839.7. Tags without a largest region are still in the war roster."""
    enemies = ("GBR", "QUE", "HBC", "ONT", "NBS", "NVS", "BIC", "ORG", "BCE",
               "SAF", "SIL", "NSW", "WAS", "SAS", "TAS", "UNT", "KAU")
    changed_tag = False
    port_owner = None
    port_flag = "1"
    no_states = None
    enforced = "0"
    wrong_target = False
    local_reads = 0

    def owner(self, path):
        assert path[0] == (WARS, 0)
        assert path[1][0] == "War.AccessAttackers"
        assert path[2] == ("=WarParticipant.GetCountry.Self", 0)
        return self.enemies[path[1][1]]

    def read(self, field, path=None):
        if not path:
            return "CHI"
        tag = self.owner(path)
        if field == "[Country.GetTagName]":
            return "CHI" if self.changed_tag and tag == "SAS" else tag
        if field == "[GetDataModelSize(Country.AccessStates)]":
            return "0" if tag == self.no_states else "1"
        raise AssertionError(field)

    def rows(self, name, fields, path=None):
        if name == WARS:
            rows = super().rows(name, fields, path)
            rows[0][3] = "0"
            rows[0][-1] = self.enforced
            return rows
        if name == "War.AccessAttackers":
            return [[tag, "100", str(int(i == 0))] for i, tag in enumerate(self.enemies)]
        if name == STATES:
            self.local_reads += 1
            return [["483", "广东东部"], ["1", "北京"]]
        if name == "Country.AccessStates":
            tag = self.owner(path)
            if tag == self.no_states:
                return []
            if tag == self.port_owner:
                return [["483", "香港", self.port_flag]]
            return [["54", "海外州", "0"]]
        if name == TREATIES:
            return []
        if name.startswith("War.AccessDiplomaticPlay.GetAllWarGoalsOfInitiatorSide"):
            return [["占领目标", "CHI" if self.wrong_target else "TIB", "GBR", "1", "1"]]
        if name.startswith("War.AccessDiplomaticPlay.GetAllWarGoalsOfTargetSide"):
            return []
        if name.startswith("War.AccessDiplomaticPlay.AccessExecutedWarGoalsAgainst"):
            return []
        return super().rows(name, fields, path)


@pytest.mark.parametrize("scenario,clear", [
    ("no_regions", True), ("nonnegotiator_port", False), ("unrelated_timer", True),
    ("timer_loss", False), ("ordinary_split", False), ("stale_roster", False),
])
def test_allied_colonies_do_not_need_to_be_largest_region_owners(scenario, clear):
    b = Coalition()
    if scenario == "no_regions":
        b.no_states = "SIL"
    if scenario == "nonnegotiator_port":
        b.port_owner = "KAU"
    if scenario in ("unrelated_timer", "timer_loss", "ordinary_split"):
        b.enforced = "1"
    if scenario == "timer_loss":
        b.wrong_target = True
    if scenario == "ordinary_split":
        b.port_owner, b.port_flag = "GBR", "0"
    b.changed_tag = scenario == "stale_roster"
    actor = Actions(b)
    actor.country_ref = lambda tag: pytest.fail("must use the war participant")
    war, = actor.wars()
    assert b.local_reads == 1
    assert len(war["port_audit"]) == 17
    assert war["settlement_clear"] is clear
    assert bool(war.get("settlement_error")) is not clear
    assert war["goals"][0]["target"] == "CHI"
    if scenario == "ordinary_split":
        assert not war["hostile_port"] and war["shared_regions"][0]["name"] == "香港"
    if scenario == "nonnegotiator_port":
        assert war["hostile_port"] and war["treaty_ports"]["KAU"][0]["name"] == "香港"
    if scenario == "unrelated_timer":
        assert not war["executed_against_player"]
        assert war["timer_goals"][0]["target"] == "TIB"
    assert war["confirmed_loss"] is (scenario == "timer_loss")
    assert (defense.peace_command(war, "CHI", defense.config(setting())) == "accept") is clear


def test_qing_1839_white_peace_preserves_the_already_enforced_british_concession():
    """Actual 1839.8.1 signatures. Hong Kong is now a non-port British split state."""
    class Qing1839(Coalition):
        enforced = "1"

        def rows(self, name, fields, path=None):
            if name == "Country.AccessStates" and self.owner(path) == "GBR":
                return [["483", "不列颠广东东部", "0"]] + [[str(n), "海外州", "0"] for n in range(10, 38)]
            if name == "War.GetAttackersWarGoals":
                return []
            if name == "War.GetDefendersWarGoals":
                return [["废除不列颠的强制条约", "GBR", "0", "0"]]
            if name == "War.AccessDiplomaticPlay.GetAllWarGoalsOfInitiatorSide":
                return [["强制执行条约港", "CHI", "GBR", "1", "1"]]
            if name == "War.AccessDiplomaticPlay.GetAllWarGoalsOfTargetSide":
                return [["废除不列颠的强制条约", "GBR", "CHI", "0", "0"]]
            return super().rows(name, fields, path)

    war, = Actions(Qing1839()).wars()
    assert war["port_audit"]["GBR"]["count"] == 29
    assert all(ports == [] for ports in war["treaty_ports"].values())
    assert war["no_losses"] and war["executed_against_player"] == []
    assert war["goals"][0]["target"] == "GBR" and not war["goals"][0]["executed"]
    assert war["timer_goals"][0]["executed"] and war["timer_goals"][0]["target"] == "CHI"
    assert war["shared_regions"] == [dict(owner="GBR", name="不列颠广东东部", region="483",
                                           state="广东东部", is_port=False)]
    assert war["support"] == 0 and war["white_peace"]
    assert war["confirmed_loss"] and not war["settlement_clear"]
    assert "强制执行条约港" in war["settlement_error"]
    assert defense.peace_command(war, "CHI", defense.config(setting())) is None


@pytest.mark.parametrize("stage,expected", [
    ("adequate", "我们不能得罪"), ("duplicate", "我们不能得罪"),
    ("few_led", "我们不能得罪"), ("unavailable", "我们不能得罪"),
])
def test_peace_first_even_with_a_large_army_and_ready_commanders(stage, expected):
    rows = [unit("A", regular=160, has_commander=stage != "few_led"),
            unit("A" if stage == "duplicate" else "B", regular=260, at_front=stage == "unavailable",
                 has_commander=False)]
    w = setting(formations=rows)
    assert qing.opium_choices(w, profile(w), 5)[0] == expected


def test_decline_unreadable_or_reciprocal_terms_regardless_of_title():
    w = setting()
    assert not diplomacy.accept_proposal(dict(kind="treaty", name="建立大使馆"), w)
    assert not diplomacy.accept_proposal(dict(kind="action", name="共同防御条约", direction="incoming"), w)
    assert not diplomacy.accept_proposal(dict(kind="action", name="其他", actor="和平"), w)
    assert not diplomacy.accept_proposal(dict(kind="?", name="和平"), w)
    assert not diplomacy.accept_proposal(dict(kind="treaty", name="保证独立", articles=[None]), w)


def test_invasion_readings_keep_assignments_and_arrivals_separate():
    class Invasions:
        def rows(self, name, fields, path=None):
            if name == "War.GetInvasions":
                return [["广东东部", "大不列颠", "1", "0", "1", "0.1", "0.02", "1", "80", "30"]]
            if name == "Invasion.GetDefendingArmies":
                return [["正蓝旗"]]
            if name == ARMIES:
                return [["正蓝旗", "0", "1"], ["直隶绿营", "0", "1"], ["四川绿营", "1", "0"]]
            raise AssertionError(name)
    invasion, = Coverage(Invasions()).invasions(0)
    assert (invasion["attacking_units"], invasion["defending_units"]) == (80, 30)
    assert invasion["assigned"] == ["正蓝旗", "直隶绿营"]
    assert invasion["defenders"] == ["正蓝旗"] and invasion["eligible"] == ["四川绿营"]


def test_optional_invasion_reads_can_fail_without_aborting_the_campaign():
    class Unavailable:
        def rows(self, name, fields, path=None):
            if name == "War.GetInvasions":
                return [["广东东部", "大不列颠", "1", "0", "1", "0.1", "0.02", "1", "", ""]]
            raise GameError("optional panel unavailable")
    invasion, = Coverage(Unavailable()).invasions(0)
    assert invasion["defenders"] is None and invasion["attacking_units"] is None
    assert invasion["eligible"] == []
    assert not deployments([dict(invasion, war="war")], [mobilized()])


@pytest.mark.parametrize("command", ["Mobilize", "Demobilize", "RaiseConscripts"])
def test_orders_confirm_the_requested_flag_and_are_idempotent(command):
    class Army:
        sent = 0

        def read(self, field, path):
            if field.startswith("[IsValid"):
                return "1"
            if field == "[MilitaryFormation.HasRaisedConscripts]":
                return str(self.sent)
            return "直隶绿营"

        def read_many(self, fields, path):
            active = bool(self.sent) if command == "Mobilize" else not self.sent
            return [str(int(active)), "0"]

        def exec(self, stmt, path):
            self.sent += 1

    actor = Coverage(Army())
    assert actor.formation_action(0, command).status == ActionStatus.APPLIED
    assert actor.formation_action(0, command).status == ActionStatus.NOOP
    assert actor.b.sent == 1


@pytest.mark.parametrize("signal", ["assigned", "arrived"])
def test_invasion_confirmation_accepts_either_command_or_arrival(signal):
    class Landing:
        sent = 0

        def read(self, field, path):
            if field.startswith("[IsValid"):
                return "1"
            if field.startswith("[IsRedundant"):
                return str(int(self.sent and signal == "assigned"))
            return "直隶绿营"

        def rows(self, name, fields, path=None):
            return [["直隶绿营"]] if self.sent and signal == "arrived" else []

        def exec(self, stmt, path):
            self.sent += 1

    actor = Coverage(Landing())
    assert actor.invasion_action(0, 0, "DeployArmyToDefend", 1).status == ActionStatus.APPLIED
    assert actor.invasion_action(0, 0, "DeployArmyToDefend", 1).status == ActionStatus.NOOP
    assert actor.b.sent == 1


def test_actual_regulars_supersede_queued_troops_and_missing_optional_fields():
    class Army:
        def rows(self, name, fields):
            values = {"MilitaryFormation.GetNameNoFormatting": "绿营",
                      "MilitaryFormation.GetCountry.GetTagName": "CHI",
                      "MilitaryFormation.GetExpectedNumRegulars": "40",
                      "MilitaryFormation.GetNumRegulars": "0",
                      "MilitaryFormation.IsMobilized": "0",
                      "MilitaryFormation.IsMobilizing": "0",
                      "IsValid(MilitaryFormation.Mobilize)": "1"}
            return [[values.get(f, "\x01optional") for f in fields]]

    army, = Coverage(Army()).formations()
    assert (army["regular"], army["expected_regular"]) == (0, 40)
    assert army["organization"] is None and army["at_front"] is None
    assert not defense.may_mobilize(army)


@pytest.mark.parametrize("command", ["SetWhitePeace", "ProposePeaceDeal", "accept"])
def test_peace_readback_waits_for_the_exact_offer_even_when_another_war_disappears(command):
    class Diplomat:
        sent = 0
        polls = 0

        def read(self, field, path=None):
            return "1" if field.startswith("[IsValid") else "CHI"

        def rows(self, name, fields):
            assert name == WARS
            if self.sent:
                self.polls += 1
            done = self.polls >= 2
            if command == "accept":
                row = ["war", "1", "1", "GBR", str(int(done))]
            else:
                active = command == "ProposePeaceDeal" and done
                draft = command == "ProposePeaceDeal" or done
                row = ["war", str(int(active)), "CHI" if active else "", str(int(draft)), str(int(active))]
            return [row] if self.sent else [row, ["other", "0", "0", "", "0"]]

        def exec(self, stmt, path):
            self.sent += 1

    actor = Actions(Diplomat())
    actor.wars = lambda: [dict(WAR, white_draft=command == "ProposePeaceDeal",
                              peace_offered=command == "accept"), dict(name="other")]
    result = actor.accept_peace(0) if command == "accept" else actor.peace(0, command)
    assert result.status == ActionStatus.APPLIED
    assert actor.b.sent == 1 and actor.b.polls == 2
