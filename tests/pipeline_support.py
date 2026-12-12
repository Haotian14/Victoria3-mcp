"""Test adapters. Force a batch through revalidation without coordinator filtering."""
from agent import executor, observe, gamedata, runner
from agent.strategy import plan
from agent.strategy.facts import derive
from test_strategy import _snap


def snapshot(**changes):
    base = dict(credit_left=1000000, credit_max=1000000, army_size=0,
                in_default=False, bankrupt=False, construction_paused=False,
                construction_goods=20000, government_construction_goods=0)
    return _snap(**{**base, **changes})


def world(snap=None, **extra):
    return observe.WorldSnapshot.capture(snap or snapshot(), **extra)


def prepare(snap=None, mem=None, **extra):
    return plan.prepare(gamedata.get(), world(snap, **extra), mem or runner.Memory())


def forced(snap, decisions):
    w = world(snap)
    gd = gamedata.get()
    intents = [plan.intent(gd, w, d, d.kind, 1) for d in decisions]
    return plan.ExecutionPlan(approved=intents, facts=derive(gd, w))


def run(snap, decisions, mem=None):
    return runner.execute(None, forced(snap, decisions), world(snap), mem or runner.Memory(), lambda _: None)


def live(monkeypatch, snap):
    monkeypatch.setattr(observe, "country", lambda b: ("test", dict(snap.country), snap.tax_level, None, snap.date))
    monkeypatch.setattr(observe, "states", lambda *a, **kw: snap.states)
    monkeypatch.setattr(observe, "buildings", lambda *a: None)
    monkeypatch.setattr(executor.Coverage, "construction_queue", lambda self: snap.government_queue or [])
    monkeypatch.setattr(observe, "snapshot", lambda *a, **kw: snap)
    monkeypatch.setattr(runner, "record_fiscal", lambda *a: None)


def stub_step(monkeypatch, snap):
    live(monkeypatch, snap)
    monkeypatch.setattr(runner.perception, "capture", lambda *a, **kw: world(snap))
