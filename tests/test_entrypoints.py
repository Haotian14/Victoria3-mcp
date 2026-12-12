"""Public entrypoints preserve their schema and share automation lifecycle."""
import asyncio
import json
from contextlib import nullcontext
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import server


def test_mcp_schema_survives_manual_action_wrapper():
    tools = {tool.name: tool for tool in asyncio.run(server.server.list_tools())}
    assert "reset_session" in tools
    action = tools["act"].input_schema
    assert action["required"] == ["kind"]
    assert action["properties"]["state"]["type"] == "integer"
    assert "params" in action["properties"]
    assert tools["play"].input_schema["properties"]["months"]["type"] == "integer"


@pytest.mark.parametrize("running,restart,resets", [(True, False, 0), (True, True, 1), (False, False, 1)])
def test_attach_keeps_session_but_restart_resets(monkeypatch, running, restart, resets):
    calls = []
    service = SimpleNamespace(write=nullcontext, reset=lambda: calls.append("reset"))
    monkeypatch.setattr(server, "sessions", service)
    monkeypatch.setattr(server, "running", lambda: running)
    monkeypatch.setattr(server, "launch", lambda **kwargs: "attached")
    monkeypatch.setattr(server, "wait_in_game", lambda *args: None)
    assert server.launch_game(restart=restart)["ok"]
    assert calls == ["reset"] * resets


def test_cli_returns_failure_for_incomplete_run(monkeypatch, capsys):
    path = Path(__file__).resolve().parents[1] / "scripts" / "play.py"
    spec = importlib.util.spec_from_file_location("v3_cli_test", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkeypatch.setattr(cli, "wait_in_game", lambda *args: None)
    monkeypatch.setattr(cli, "Clock", lambda b: SimpleNamespace(pause=lambda: None))
    result = dict(country="CHI", start="1836.1.1", end="1836.1.1", months=0,
                  seconds=1, stopped="出错：ExecutionUncertain", start_metrics={}, end_metrics={}, actions={})
    service = SimpleNamespace(play=lambda *args, **kwargs: result)
    args = SimpleNamespace(months=1, save="", tag="", advise=False, label="", baseline=False)
    assert cli.run(args, object(), service) == 1
    assert "ExecutionUncertain" in capsys.readouterr().out


def test_cli_json_matches_coordinator(monkeypatch, capsys):
    from pipeline_support import prepare, world
    path = Path(__file__).resolve().parents[1] / "scripts" / "play.py"
    spec = importlib.util.spec_from_file_location("v3_cli_test", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkeypatch.setattr(cli, "wait_in_game", lambda *args: None)
    monkeypatch.setattr(cli, "Clock", lambda b: SimpleNamespace(pause=lambda: None))
    plan = prepare()
    service = SimpleNamespace(advise=lambda: (world(), plan))
    args = SimpleNamespace(months=1, save="", tag="", advise=True, json=True, baseline=False, label="")
    assert cli.run(args, object(), service) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(plan.to_dict()))
