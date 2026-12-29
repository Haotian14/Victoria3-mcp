"""Determinism, isolation, entry points and drift without connecting a bridge."""
import asyncio
import json
from dataclasses import FrozenInstanceError, asdict, replace
from types import SimpleNamespace

import pytest

from agent import executor, gamedata, observe, runner, server
from agent.actions import ActionResult, ActionStatus
from agent.game import Date
from agent.strategy import plan
from agent.strategy.config import Decision
from pipeline_support import forced, live, prepare, snapshot, world
from test_strategy import _row


def populated(**changes):
    s = snapshot(**{**dict(money=27000000, income=450000, balance=81000,
                           expenses=369000, construction=120, authority=400), **changes})
    st = observe.StateRow(0, 10, "州", 100, 20, 50, 5000000, 0, unemployed=50000)
    st.buildings = {"building_logging_camp":_row("building_logging_camp", 2)}
    s.states = [st]
    s.prices = {"wood":dict(price=32, base=20, buy=1300, sell=500)}
    return s


def test_immutable_world_is_detached_including_nested_rows_and_metadata():
    s = populated()
    s.country.update(reserved_weekly=1, bureaucracy_target=2, government_queue_limit=0,
                     committed_laws={"legacy"}, military=100)
    w = world(s, events=[{"id":42,"options":[{"option":1}]}])
    assert not {"reserved_weekly","government_queue_limit","bureaucracy_target","committed_laws","military"} & w.country.keys()
    s.states[0].buildings.clear()
    s.country["balance"] = -1
    s.prices["wood"]["price"] = 0
    assert w.country["balance"] == 81000 and w.prices["wood"]["price"] == 32
    with pytest.raises(TypeError):
        w.country["balance"] = 0
    with pytest.raises(TypeError):
        w.events[0]["options"][0]["option"] = 2
    with pytest.raises(FrozenInstanceError):
        w.states[0].buildings["building_logging_camp"].levels = 0
    with pytest.raises(FrozenInstanceError):
        w.date = Date(1840,1,1)


def test_preview_matches_actual_dispatch_and_does_not_change_memory(monkeypatch):
    s = populated()
    w = world(s, wars=[], journal={"decisions":[dict(possible=True, name="取消鸦片禁令")]},
              proposals=[dict(name="和平", actor="abc", kind="treaty")],
              diplomacy={"RUS":[dict(action="increase_relations",valid=True)]})
    live(monkeypatch,s)
    monkeypatch.setattr(runner.perception,"capture",lambda _, **kw: w)
    mem = runner.Memory()
    original = asdict(mem)
    sent = []
    monkeypatch.setattr(executor,"send", lambda a,i,*_: sent.append(i.key) or ActionResult(True, i.kind))
    monkeypatch.setattr(server.sessions, "advise", lambda:runner.advise(None, mem))
    preview = server.advise()["execution_plan"]
    assert not sent and original == asdict(mem)
    kinds = {i["kind"] for i in preview["approved"]}
    assert {"diplomacy","proposal","set_wage","research","build","set_tax"} <= kinds
    result = runner.step(None, mem)
    assert result["execution_plan"] == preview
    assert [i["id"] for i in preview["approved"]] == sent == [r["id"] for r in result["action_results"]]
    assert all(r["status"] == "applied" for r in result["action_results"])
    assert not result["replans"]
    json.dumps(asdict(mem),allow_nan=False)
    assert runner.step(None, mem)["reused"] and len(sent) == len(preview["approved"])
    assert runner.advise(None,mem)[1].interrupt == "already_executed"
    assert mem.previous["goods"]["wood"] == s.prices["wood"]


@pytest.mark.parametrize("day,valid", [("1836.12.2", True), ("1836.11.1", False), ("1837.1.1", False),
                                       ("1837.2.1", False), ("1836.12.32", False), (None, False)])
def test_previous_market_only_compares_adjacent_months_after_restore(day, valid):
    s = populated()
    s.date = Date(1837, 1, 1)
    memory = runner.Memory(previous=dict(date=day, goods=s.prices))
    saved = json.loads(json.dumps(asdict(memory)))
    prior = prepare(s, runner.Memory(**saved)).facts.previous_prices
    if valid:
        assert prior["wood"]["sell"] == 500
        with pytest.raises(TypeError):
            prior["wood"]["sell"] = 0
    else:
        assert prior is None


def test_event_invalidates_first_plan_and_new_cash_controls_replan(monkeypatch):
    s = populated()
    event = dict(key="event", title="event", id=1,
                 options=[dict(option=0, text="支付 £100", enabled=True)])
    w = world(s, events=[event])
    live(monkeypatch,s)
    monkeypatch.setattr(runner.perception,"capture",lambda _, **kw: w if s.country["balance"] > 0 else world(s))
    def send(a,item,*args):
        if item.kind == "event":
            s.country.update(money=1200000,balance=-40000)
        return ActionResult(True,item.kind)
    monkeypatch.setattr(executor,"send",send)
    result = runner.step(None,runner.Memory())
    assert result["execution_plan"]["interrupt"] == "event"
    assert result["execution_plan"]["approved"][0]["cost"]["cash"] == 100
    assert result["replans"][0]["reason"] == "event"
    kinds = [i["kind"] for i in result["replans"][0]["plan"]["approved"]]
    assert "pause" in kinds and "build" not in kinds and "set_tax" in kinds


@pytest.mark.parametrize("change", [dict(sol=9.4),dict(radicals=120000)])
def test_distress_drives_tax_relief_across_serialized_sessions(change):
    mem = runner.Memory(previous=dict(date="1836.1.1",sol=10,radicals=100000))
    s = snapshot(money=10000000, balance=5000, sol=10, radicals=100000)
    s.date = Date(1836,2,1)
    assert all(i.kind!="set_tax" for i in prepare(s,mem).approved)
    s.country.update(change)
    p = prepare(s,runner.Memory(**json.loads(json.dumps(asdict(mem)))))
    assert p.facts.distress
    assert any(i.kind=="set_tax" and i.args["level"]=="Low" for i in p.approved)


@pytest.mark.parametrize("change", [dict(credit_left=999),dict(interest=1),dict(in_default=True),
                                     dict(bankrupt=True),dict(loan_penalty=True),dict(money=0),
                                     dict(balance=-10000000),dict(credit_max=None)])
def test_hard_stop_before_writes(change):
    with pytest.raises(runner.FiscalStop):
        runner.validate(world(populated(**change)))


@pytest.mark.parametrize("drift", ["date","cash","queue","country","state"])
def test_runtime_drift_prevents_stale_write(monkeypatch,drift):
    s = populated()
    p = forced(s,[Decision("build",dict(state=10,building="building_logging_camp"))])
    w = world(s)
    live(monkeypatch,s)
    if drift=="date":
        s.date = Date(1836,1,2)
    if drift=="cash":
        s.country["money"]=0
    if drift=="queue":
        s.government_queue=[dict(state_id=10,building="building_logging_camp")]
    if drift=="country":
        s.country["tag"]="PRU"
    if drift=="state":
        s.states=[]
    monkeypatch.setattr(executor,"send",lambda *args:pytest.fail("stale target"))
    result = executor.execute(None,p,w,runner.Memory(),lambda _:None)
    assert result[0].status == ActionStatus.BLOCKED


def test_state_and_building_paths_are_relocated(monkeypatch):
    s = populated()
    key = "building_logging_camp"
    p = forced(s,[Decision("build",dict(state=10,building=key))])
    w = world(s)
    live(monkeypatch,s)
    s.states[0].index=17
    s.states[0].buildings[key].path=[("states",17),("buildings",4)]
    def send(a,i,live,ledger):
        assert live.state(10).buildings[key].path == [("states",17),("buildings",4)]
        return ActionResult(True,"build")
    monkeypatch.setattr(executor,"send",send)
    assert executor.execute(None,p,w,runner.Memory(),lambda _:None)[0].ok


def test_dependency_fails_closed_when_first_action_rejected(monkeypatch):
    s = populated()
    s.researching="empiricism"
    w = world(s,research_queue=[])
    p = plan.prepare(gamedata.get(),w,runner.Memory())
    queued = [i for i in p.approved if i.kind=="queue_research"]
    assert len(queued)==2
    live(monkeypatch,s)
    calls=[]
    monkeypatch.setattr(executor,"send",lambda a,i,*_: calls.append(i.key) or ActionResult(False,i.key))
    result=executor.execute(None,replace(p,approved=queued),w,runner.Memory(),lambda _:None)
    assert [r.status.value for r in result]==["rejected","blocked"]
    assert calls==[queued[0].key]


def test_action_schema_and_manual_receipts(monkeypatch):
    tools = {t.name for t in asyncio.run(server.server.list_tools())}
    assert {"set_tax","build","enact_law","research","action_schema","act","get_state","reset_session"} <= tools
    assert "level" in server.action_schema("set_wage")["parameters"]
    for kind, params in (("fake",{}),("build",{"state":True}),("set_wage",{"which":"Government","level":1}),
                         ("set_tax",{"level":"High","typo":1})):
        assert server.manual(kind,params)["status"]=="blocked"
    monkeypatch.setattr(server.Coverage,"set_tax",lambda self,l:ActionResult(True,"tax",after=l))
    assert server.manual("set_tax",{"level":"Low"}) == server.manual("set_tax",level="Low")
    from agent.bridge import BridgeError
    def lost(*args):
        raise BridgeError("unknown")
    monkeypatch.setattr(server.Coverage,"set_tax",lost)
    assert server.manual("set_tax",level="Low")["status"]=="unknown"


def test_drift_before_first_action_replaces_the_batch(monkeypatch):
    s = populated()
    stale = world(s)
    s.country.update(money=1200000, balance=-40000)
    live(monkeypatch, s)
    worlds = iter([stale, world(s)])
    monkeypatch.setattr(runner.perception, "capture", lambda _, **kw: next(worlds))
    sent = []
    monkeypatch.setattr(executor, "send", lambda a, i, *_: sent.append(i.kind) or ActionResult(True, i.kind))
    result = runner.step(None, runner.Memory())
    assert result["replans"][0]["reason"] == "state_changed"
    assert "pause" in sent and "build" not in sent
    assert sent == [i["kind"] for i in result["replans"][0]["plan"]["approved"]]


def test_missing_finance_stops_both_preview_and_execution(monkeypatch):
    w = world(populated(credit_max=None))
    monkeypatch.setattr(runner.perception, "capture", lambda _, **kw: w)
    for entry in (runner.advise, runner.step):
        with pytest.raises(runner.FiscalStop, match="credit_max"):
            entry(None, runner.Memory())
