"""Exercise the complete campaign controller against the same public tool surface."""
from contextlib import nullcontext
from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import shutil

import pytest

from agent import campaign
from agent.campaign import Campaign, Date, RecoveryRequired, load_json
from agent.bridge import BridgeError


def write_save(path, date="1837.1.1", name="大清", version="1.15.3"):
    path.write_bytes(f'SAV01\nmeta_data={{\n game_date={date}\n name="{name}"\n version="{version}"\n}}\n'.encode())


class Tools:
    def __init__(self, root):
        self.root = root
        self.sessions = self
        self.pid = 0
        self.session_id = "test"
        self.actions = []
        self.date = campaign.OPENING
        self.memory = {"blocked": {"foo": 22042}}
        self.tag = "CHI"
        self.after_month = lambda: None
        self.failed = False

    def write(self):
        return nullcontext()

    def expect(self, session_id, generation, tag, date):
        assert generation == self.control()["generation"] and self.tag == tag and date == self.date
        return nullcontext()

    def health(self):
        return {"ok": bool(self.pid), "pid": self.pid, "base": "123"}

    def running(self):
        return bool(self.pid)

    def new_game(self, tag, restart):
        assert not self.pid or restart
        self.pid = 10
        self.date = campaign.OPENING
        self.actions.append("new")
        return {"ok": True, "tag": tag, "version": "1.15.3", "date": str(self.date)}

    def launch_game(self, save, restart):
        assert not self.pid or restart
        self.pid = 20
        self.memory = {}
        self.actions.append(save)
        self.date = Date.parse(campaign.save.peek_meta(self.root / f"{save}.v3")["game_date"])
        return {"ok": True}

    def control(self):
        return dict(id=self.session_id, generation=f"{self.pid}:123", last_date=str(self.date),
                    tag=self.tag, memory=deepcopy(self.memory), operation=None, schema=1)

    def resume_clock(self, *args):
        self.actions.append("resume")

    def restore_control(self, saved):
        assert saved["last_date"] == str(self.date)
        self.session_id = saved["id"]
        self.memory = saved["memory"]
        self.actions.append("restore")

    def get_state(self, states_limit, buildings):
        return {"tag": self.tag, "date": str(self.date), "money": 1_000_000, "country": "大清"}

    def query(self, text):
        assert text == "[TimeKeeper.IsPaused]"
        return {"raw": "1"}

    def advise(self):
        self.actions.append("advise")
        return {"plan": ["preview"]}

    def play(self, months, label):
        assert months == 1
        self.actions.append(str(self.date))
        start = self.date
        self.date = start.next_month()
        self.memory.update(last_step_date=str(start), last_observed_date=str(self.date))
        if start.year != self.date.year:
            write_save(self.root / "autosave.v3", str(self.date))
        self.after_month()
        return dict(start=str(start), end=str(self.date), end_metrics={"gdp": 123},
                    stopped="已走满 1 个月", months=1, seconds=1, log_tail=[],
                    action_outcomes={"build": {"applied": 1}})

    def checkpoint(self, label, date, country):
        name = f"v3mcp_{label}"
        shutil.copyfile(self.root / "autosave.v3", self.root / f"{name}.v3")
        return {"ok": True, "save": name}


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(campaign.paths, "save_dir", lambda: str(tmp_path))
    monkeypatch.setattr(campaign.gamedata, "validate_installed_version", lambda: None)
    monkeypatch.setattr(campaign.time, "sleep", lambda _: None)
    task = Campaign(Tools(tmp_path), "run1", logs=tmp_path)
    return task


def test_native_entry_verifies_before_play_and_keeps_distinct_annual_save(run):
    run.run("new", until=Date(1841, 1, 1))
    state = load_json(run.path)
    assert run.tools.actions[:3] == ["new", "advise", "1836.1.1"]
    assert state["status"] == "milestone"
    assert state["months"] == 60 and state["outcomes"]["applied"] == 60
    assert state["date"] == "1841.1.1"
    assert len(state["checkpoints"]) == 5
    assert state["last_save"] == "v3mcp_run1_1841"
    assert campaign.latest(run.logs) == run.label
    assert run.check_replacement(run.folder / "save-1841.json")
    (run.logs / "autosave.v3").write_text("rotated")
    with pytest.raises(RecoveryRequired, match="独立"):
        run.check_replacement(run.folder / "save-1841.json")


def test_month_end_stop_then_resume_same_world_and_target(run):
    def request():
        if run.tools.date == Date(1836, 4, 1):
            run.stop_file.touch()
    run.tools.after_month = request
    run.run("new", until=Date(1837, 1, 1))
    assert run.data["status"] == "stopped" and run.data["months"] == 3
    second = Campaign(run.tools, run.label, run.logs)
    second.run("resume")
    assert second.data["months"] == 12 and second.data["status"] == "milestone"
    assert run.tools.actions.count("1836.4.1") == 1
    assert not run.stop_file.exists()


@pytest.mark.parametrize("mismatch", ["pid", "tag", "date"])
def test_resume_refuses_a_different_or_changed_game(run, mismatch):
    run.tools.after_month = run.stop_file.touch
    run.run("new")
    setattr(run.tools, mismatch, dict(pid=99, tag="GBR", date=Date(1836, 3, 1))[mismatch])
    actions = list(run.tools.actions)
    with pytest.raises(RecoveryRequired):
        run.run("resume")
    assert run.tools.actions == actions


def test_verified_disk_restore_uses_matching_not_current_memory(run):
    run.run("new", until=Date(1837, 1, 1))
    run.tools.pid = 0
    run.tools.memory["blocked"] = {"wrong": 1}
    run.run("resume", until=Date(1838, 1, 1))
    assert run.tools.actions[-14:-12] == ["v3mcp_run1_1837", "restore"]
    assert run.tools.memory["blocked"] == {"foo": 22042}
    assert run.data["recoveries"] == 1
    assert run.data["months"] == 24


@pytest.mark.parametrize("corrupt", ["save", "control"])
def test_tampered_data_never_replayed(run, corrupt):
    run.run("new", until=Date(1837, 1, 1))
    run.tools.pid = 0
    record = run.data["checkpoints"][0]
    path = Path(record["path"]) if corrupt == "save" else run.folder / record["control"]
    with path.open("ab") as f:
        f.write(b" ")
    with pytest.raises(RecoveryRequired, match="没有可验证"):
        run.run("resume", until=Date(1838, 1, 1))
    assert "restore" not in run.tools.actions


def test_no_implicit_restart_or_old_template(run):
    run.tools.pid = 7
    with pytest.raises(RecoveryRequired, match="已在运行"):
        run.run("new")
    assert not run.tools.actions
    run.tools.pid = 0
    write_save(run.logs / "old.v3", version="1.13.11")
    with pytest.raises(RecoveryRequired, match="版本"):
        run.run("load", source="old")
    assert not run.tools.actions


def test_load_and_stop_at_real_campaign_end(run):
    write_save(run.logs / "endgame.v3", date="1935.12.1")
    run.run("load", source="endgame")
    assert run.data["status"] == "finished" and run.data["date"] == "1936.1.1"
    assert run.tools.actions == ["endgame", "advise", "1935.12.1"]


def test_century_offline_uses_one_month_per_step_and_pairs_all_archives(run, monkeypatch):
    """Exercise the real coordinator with a deterministic clock and tiny temp-file saves."""
    from agent import bridge, game

    def forbidden(*args, **kwargs):
        pytest.fail("the offline campaign must not launch or connect to a game")
    monkeypatch.setattr(bridge.Bridge, "__init__", forbidden)
    monkeypatch.setattr(game, "launch", forbidden)
    run.run("new")
    state = load_json(run.path)
    assert (state["status"], state["date"], state["months"]) == ("finished", "1936.1.1", 1200)
    assert state["outcomes"] == {"applied": 1200} and state["errors"] == 0
    assert len(state["checkpoints"]) == 100
    saved = [r for r in state["checkpoints"] if r["save"] != "autosave"]
    assert len(saved) == 21
    assert all(campaign.checkpoint_control(run.folder, state, r)["last_date"] == r["game_date"] for r in saved)
    rows = [json.loads(raw) for raw in (run.folder / "months.jsonl").read_bytes().splitlines()]
    assert [r["start"] for r in rows] == [f"{1836 + i // 12}.{i % 12 + 1}.1" for i in range(1200)]
    assert all(Date.parse(r["start"]).next_month() == Date.parse(r["end"]) for r in rows)


def test_only_transient_read_errors_recover(run, monkeypatch):
    original = run.advance
    seq = iter([True, False])
    def one_outage():
        if next(seq, False):
            raise BridgeError("offline")
        original()
    monkeypatch.setattr(run, "advance", one_outage)
    run.run("new", until=Date(1837, 1, 1))
    assert run.data["errors"] == run.data["recoveries"] == 1
    assert run.data["months"] == 12


def test_uncertain_write_never_retries(run, monkeypatch):
    def fail(**kwargs):
        run.tools.actions.append("attempt")
        return dict(start="1836.1.1", end="1836.1.1", seconds=3, stopped="出错：ExecutionUncertain",
                    error_type="ExecutionUncertain", action_outcomes={"build": {"unknown": 1}}, log_tail=[])
    monkeypatch.setattr(run.tools, "play", fail)
    with pytest.raises(RecoveryRequired, match="ExecutionUncertain"):
        run.run("new")
    assert run.tools.actions.count("attempt") == 1
    assert run.data["status"] == "blocked"


def test_stale_autosave_for_same_year_rejected(run, monkeypatch):
    write_save(run.logs / "autosave.v3")
    deadline = iter([0, .1, .3, .5, 1])
    monkeypatch.setattr(campaign.time, "monotonic", lambda: next(deadline))
    with pytest.raises(RecoveryRequired):
        campaign.fresh_autosave(10**24, "1837.1.1", "大清", "1.15.3", timeout=1)


@pytest.mark.parametrize("bad", ["../path", "-bad", "two words", "X" * 41])
def test_labels_stay_inside_log_directory(bad):
    with pytest.raises(ValueError):
        campaign.valid_label(bad)


def test_stop_at_save_finishes_year_and_system_restart_keeps_same_cooldowns(run):
    run.tools.after_month = run.stop_at_save.touch
    run.run("new", until=Date(1840, 1, 1))
    assert run.data["status"] == "stopped" and run.data["date"] == "1837.1.1"
    assert run.data["last_save"] == "v3mcp_run1_1837"
    run.tools.after_month = run.stop_file.touch
    run.run("resume", reload_save=True)
    assert run.tools.actions[-3:] == ["v3mcp_run1_1837", "restore", "1837.1.1"]
    assert run.data["months"] == 13 and run.data["until"] == "1840.1.1"
    assert run.tools.memory["blocked"] == {"foo": 22042}
    assert not run.stop_at_save.exists()


def test_reload_never_discards_unsaved_months(run):
    run.run("new", until=Date(1837, 1, 1))
    run.tools.after_month = run.stop_file.touch
    run.run("resume", until=Date(1838, 1, 1))
    assert run.data["date"] == "1837.2.1"
    with pytest.raises(RecoveryRequired, match="旧存档"):
        run.run("resume", reload_save=True)
    assert "restore" not in run.tools.actions
    assert run.tools.date == Date(1837, 2, 1)


def test_restart_receipt_does_not_allow_same_date_different_economy(run):
    run.run("new", until=Date(1837, 1, 1))
    proof = run.folder / "save-1837.json"
    receipt = load_json(proof)
    receipt["signature"]["money"] += 10
    campaign.atomic_json(proof, receipt)
    with pytest.raises(RecoveryRequired):
        run.check_replacement(proof)
    assert "restore" not in run.tools.actions


def test_verified_restore_skips_rotated_autosave_without_using_newer_memory(run):
    run.run("new", until=Date(1841, 1, 1))
    def stop():
        if run.tools.date == Date(1842, 2, 1):
            run.stop_file.touch()
    run.tools.after_month = stop
    run.run("resume", until=Date(1843, 1, 1))
    assert run.data["last_save"] == "autosave"
    run.tools.pid = 0
    write_save(run.logs / "autosave.v3", date="1900.1.1")
    run.tools.after_month = run.stop_file.touch
    run.run("resume")
    assert run.tools.date == Date(1841, 2, 1)
    assert run.data["months"] == 61
    assert run.data["superseded"][0]["game_date"] == "1842.1.1"
    assert run.data["last_save"] == "v3mcp_run1_1841"


def test_branch_verifies_save_and_uses_parent_strategy_memory_without_modifying_it(run):
    run.run("new", until=Date(1837, 1, 1))
    original = run.path.read_bytes()
    fork = Campaign(run.tools, "experiment", run.logs)
    fork.tools.after_month = fork.stop_file.touch
    fork.run("branch", source=run.label, year=1837, replace=run.folder/"save-1837.json",
             until=Date(1842, 1, 1))
    assert run.path.read_bytes() == original
    assert fork.data["first"] == "1837.1.1" and fork.data["months"] == 1
    assert fork.data["parent"] == "run1"
    assert fork.tools.memory["blocked"] == {"foo": 22042}
    assert fork.tools.actions[-4:] == ["v3mcp_run1_1837", "restore", "advise", "1837.1.1"]


def test_branch_never_substitutes_a_rotating_autosave(run):
    run.run("new", until=Date(1838, 1, 1))
    with pytest.raises(RecoveryRequired, match="独立"):
        campaign.branch_source(run.logs, run.label, 1837, "CHI", "1.15.3")
    assert run.data["status"] == "milestone"


def test_replace_saved_only_restarts_an_exact_independent_checkpoint(run):
    assert not run.check_replacement("latest")
    run.run("new", until=Date(1837, 1, 1))
    task = Campaign(run.tools, "next_run", run.logs)
    assert task.check_replacement("latest")
    run.tools.date = Date(1837, 1, 2)
    with pytest.raises(RecoveryRequired, match="拒绝重启"):
        task.check_replacement("latest")


@pytest.mark.parametrize("bad", ["session", "generation", "pending", "unconfirmed", "date"])
def test_replace_saved_does_not_discard_unpaired_controller(run, bad, monkeypatch):
    run.run("new", until=Date(1837, 1, 1))
    other = Campaign(run.tools, "fresh", run.logs)
    saved = run.tools.control()
    if bad == "session":
        saved["id"] = "different"
    if bad == "generation":
        saved["generation"] = "10:other"
    if bad == "date":
        saved["last_date"] = "1837.1.2"
    if bad == "pending":
        saved["memory"]["advance_to"] = "1837.2.1"
    if bad == "unconfirmed":
        saved["memory"]["unconfirmed"] = {"key": "tax"}
    monkeypatch.setattr(run.tools, "control", lambda: saved)
    with pytest.raises(RecoveryRequired):
        other.run("new", replace="latest")
    assert not other.path.exists()
    assert run.tools.actions.count("new") == 1


@pytest.mark.parametrize("bad", ["date", "memory", "pending", "session"])
def test_reload_validates_sidecar_before_restarting_game(run, bad):
    run.run("new", until=Date(1837, 1, 1))
    record = run.data["checkpoints"][-1]
    path = run.folder / record["control"]
    control = load_json(path)
    if bad == "date":
        control["last_date"] = "1836.12.1"
    if bad == "memory":
        control["memory"]["last_observed_date"] = "1837.3.1"
    if bad == "pending":
        control["memory"]["step_in_progress"] = "1837.1.1"
    if bad == "session":
        control["id"] = "other"
    campaign.atomic_json(path, control)
    record["control_hash"] = campaign.sha256(path)
    campaign.atomic_json(run.path, run.data)
    before = list(run.tools.actions)
    with pytest.raises(RecoveryRequired):
        run.run("resume", reload_save=True)
    assert run.tools.actions == before


def test_branch_uses_legacy_parent_and_separate_latest_restart_receipt(run, monkeypatch):
    monkeypatch.delenv("V3MCP_STRATEGY", raising=False)
    parent = Campaign(run.tools, "qing-v3", run.logs)
    run.tools.session_id = "parent"
    parent.run("new", until=Date(1841, 1, 1))
    parent.data.pop("runs")
    campaign.atomic_json(parent.path, parent.data)
    original = parent.path.read_bytes()
    active = Campaign(run.tools, "qing-v4", run.logs)
    run.tools.pid = 0
    run.tools.session_id = "active"
    run.tools.memory = {"blocked": {"other": 1}}
    custom = run.logs / "custom.json"
    campaign.atomic_json(custom, {**campaign.cfg(), "custom": True})
    active.run("new", until=Date(1842, 1, 1), strategy=custom)
    legacy = active.folder / "save-1842.json"
    receipt = load_json(legacy)
    receipt.pop("generation")
    receipt.pop("session")
    campaign.atomic_json(legacy, receipt)
    fork = Campaign(run.tools, "qing-growth", run.logs)
    fork.run("branch", source="qing-v3", year=1841, until=Date(1846, 1, 1), replace="latest")
    assert fork.data["status"] == "milestone" and fork.data["months"] == 60
    assert fork.data["session"] == "parent"
    assert fork.data["last_save"] == "v3mcp_qing-growth_1846"
    assert fork.data["runs"][-1]["strategy_override"] is False
    assert run.tools.memory["blocked"] == {"foo": 22042}
    assert parent.path.read_bytes() == original
    assert campaign.latest(run.logs) == "qing-growth"


def test_resume_inherits_custom_strategy_even_after_source_changes(run, monkeypatch):
    monkeypatch.delenv("V3MCP_STRATEGY", raising=False)
    custom = run.logs / "override.json"
    config = {**campaign.cfg(), "probe": "first"}
    custom.write_text(json.dumps(config), encoding="utf-8-sig")
    digest = campaign.sha256(custom)
    observed = []
    def stop():
        observed.append(campaign.cfg().get("probe"))
        run.stop_file.touch()
    run.tools.after_month = stop
    run.run("new", strategy=custom)
    snapshot = run.folder / f"strategy-{digest[:12]}.json"
    assert snapshot.read_bytes() == custom.read_bytes()
    campaign.atomic_json(custom, {**config, "probe": "second"})
    run.run("resume")
    assert run.data["runs"][-1]["strategy"] == digest
    snapshot.write_bytes(b"{}")
    with pytest.raises(RecoveryRequired, match="策略副本校验失败"):
        run.run("resume")
    run.run("resume", strategy=custom)
    assert observed == ["first", "first", "second"]
    assert campaign.cfg().get("probe") is None


def test_pre_strategy_campaign_still_resumes(run):
    run.tools.after_month = run.stop_file.touch
    run.run("new")
    run.data.pop("runs")
    campaign.atomic_json(run.path, run.data)
    run.run("resume")
    assert run.data["months"] == 2


@pytest.mark.parametrize("stage", ["opening", "advise", "resume", "restore", "final"])
def test_readback_retries_do_not_repeat_launch_or_month(run, monkeypatch, stage):
    run.tools.after_month = run.stop_file.touch
    if stage in ("resume", "restore"):
        run.run("new", until=Date(1838, 1, 1)) if stage == "resume" else None
        if stage == "restore":
            write_save(run.logs / "initial.v3", date="1836.1.1")
            run.run("load", source="initial")
            run.tools.pid = 0
    method = {"advise": "advise", "resume": "health"}.get(stage, "get_state")
    original = getattr(run.tools, method)
    failures = []
    def interrupted(*args, **kwargs):
        if not failures and (stage != "final" or "1836.1.1" in run.tools.actions):
            failures.append(stage)
            raise BridgeError("read unavailable")
        return original(*args, **kwargs)
    monkeypatch.setattr(run.tools, method, interrupted)
    run.run("resume" if stage in ("resume", "restore") else "new")
    assert failures == [stage] and run.data["errors"] == 1
    assert run.data["status"] == "stopped"
    if stage == "restore":
        assert run.tools.actions.count("initial") == 2  # Original load and a single disk restore.
        assert run.tools.actions.count("restore") == 1
    else:
        assert run.tools.actions.count("new") == run.tools.actions.count("1836.1.1") == 1


def test_final_year_has_independent_save_even_outside_five_year_cycle(run):
    write_save(run.logs / "late.v3", date="1934.12.1")
    run.run("load", source="late")
    assert run.data["status"] == "finished"
    assert [c["save"] for c in run.data["checkpoints"]] == [
        "late", "v3mcp_run1_1935", "v3mcp_run1_1936"]
    assert not run.data.get("final_save_warning")


def test_no_terminal_autosave_keeps_verified_prior_year_and_warning(run, monkeypatch, capsys):
    write_save(run.logs / "late.v3", date="1934.12.1")
    source = run.logs / "autosave.v3"
    def no_final_autosave():
        if run.tools.date == campaign.END:
            write_save(source, date="1935.1.1")
            os.utime(source, (1, 1))
    run.tools.after_month = no_final_autosave
    ticks = iter(range(1000))
    monkeypatch.setattr(campaign.time, "monotonic", lambda: next(ticks))
    run.run("load", source="late")
    status = load_json(run.path)
    assert status["status"] == "finished" and status["date"] == "1936.1.1"
    assert status["months"] == 13 and "终局自动存档" in status["final_save_warning"]
    assert status["last_save"] == "v3mcp_run1_1935"
    assert status["checkpoints"][-1]["game_date"] == "1935.1.1"
    assert not (run.folder / "save-1936.json").exists()
    assert not (run.logs / "v3mcp_run1_1936.v3").exists()
    assert (run.folder / "year-1936.json").exists()
    with pytest.raises(RecoveryRequired, match="拒绝重启"):
        run.check_replacement("latest")
    spec = importlib.util.spec_from_file_location("campaign_cli_test", campaign.ROOT / "scripts" / "campaign.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    capsys.readouterr()
    cli.describe(run.folder, False)
    assert status["final_save_warning"] in capsys.readouterr().out
    run.tools.pid = 0
    with pytest.raises(RecoveryRequired, match="已到达终点"):
        run.run("resume")
    assert "restore" not in run.tools.actions


@pytest.mark.parametrize("fault", ["not_terminal", "unverified", "changed", "pending", "no_step", "pid"])
def test_terminal_exception_never_accepts_insufficient_evidence(run, monkeypatch, fault):
    year = 1935 if fault == "not_terminal" else 1936
    write_save(run.logs / "late.v3", date=f"{year - 1}.12.1")
    def missing(*args, **kwargs):
        if fault == "unverified":
            raise RecoveryRequired("new file failed verification")
        if fault == "changed":
            original = run.tools.get_state
            monkeypatch.setattr(run.tools, "get_state", lambda **kw: {**original(**kw), "money": 0})
        if fault == "pending":
            run.tools.memory["unconfirmed"] = {"key": "tax"}
        if fault == "no_step":
            run.tools.memory["last_step_date"] = None
        if fault == "pid":
            run.tools.pid += 1
        raise campaign.MissingAutosave("no new file")
    monkeypatch.setattr(campaign, "fresh_autosave", missing)
    with pytest.raises(RecoveryRequired):
        run.run("load", source="late")
    assert run.data["status"] == "blocked"
    assert run.data["last_save"] == "late"
    assert not (run.folder / f"save-{year}.json").exists()


def test_conflicting_fresh_file_is_not_a_missing_terminal_save(run, monkeypatch):
    write_save(run.logs / "autosave.v3", date="1935.1.1")
    ticks = iter(range(5))
    monkeypatch.setattr(campaign.time, "monotonic", lambda: next(ticks))
    with pytest.raises(RecoveryRequired) as failure:
        campaign.fresh_autosave(0, "1936.1.1", "大清", "1.15.3", timeout=4)
    assert not isinstance(failure.value, campaign.MissingAutosave)
