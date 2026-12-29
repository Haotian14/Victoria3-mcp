"""Offline campaign with the actual play loop, lease and persisted session."""
from dataclasses import replace
from pathlib import Path

import pytest

from agent import campaign, runner, session
from agent.bridge import BridgeError
from agent.campaign import Campaign, Date, RecoveryRequired, load_json
from pipeline_support import snapshot
from test_campaign import Tools, write_save


class OfflineGame(Tools):
    url = "offline"

    def __init__(self, root):
        super().__init__(root)
        self.sessions = session.SessionService(self, root)
        self.paused = True
        self.lost = None
        self.decisions = []
        self.crashes = 0

    def launch_game(self, save, restart):
        result = super().launch_game(save, restart)
        self.sessions.reset()
        return result

    def query(self, text):
        assert text == "[TimeKeeper.IsPaused]"
        return {"raw": str(int(self.paused))}

    def advise(self):
        self.sessions._bind()
        return super().advise()

    def play(self, months, label):
        return self.sessions.play(months, label=label)


class OfflineClock:
    def __init__(self, bridge):
        self.game = bridge

    def date(self):
        return self.game.date

    def paused(self):
        return self.game.paused

    def pause(self):
        self.game.paused = True

    def run_until(self, target, **kwargs):
        game = self.game
        if game.lost == "midmonth":
            game.lost = None
            game.date = Date(self.date().year, self.date().month, 18)
            game.paused = False
            raise BridgeError("lost clock reply")
        if game.lost == "crash" and self.date() == Date(1837, 3, 1):
            game.pid = 0
            game.crashes += 1
            if game.crashes > 4:
                pytest.fail("repeating crash must have a finite retry budget")
            raise BridgeError("process gone")
        if target.year != self.date().year:
            write_save(game.root / "autosave.v3", str(target))
            if game.lost == "new_year":
                game.lost = None
                game.date = Date(target.year, 1, 2)
                raise BridgeError("lost January pause reply")
        game.date = target
        return game.date


def offline_step(game, memory, note, checkpoint):
    day = str(game.date)
    game.decisions.append(day)
    memory.last_observed_date = memory.step_in_progress = day
    checkpoint(memory)
    if game.lost == "write" and game.date == Date(1837, 1, 1):
        game.pid = 0
        memory.unconfirmed = dict(key="tax", kind="set_tax", args={"level": "Low"},
                                  date=day, tag=game.tag)
        checkpoint(memory)
        raise BridgeError("write may have been sent")
    memory.blocked["probe"] = game.date.year * 12 + game.date.month
    memory.last_step_date = day
    memory.last_step_result = dict(date=day, metrics={"date": day}, results=[])
    memory.step_in_progress = None
    checkpoint(memory)
    return memory.last_step_result


@pytest.fixture
def task(tmp_path, monkeypatch):
    monkeypatch.setattr(campaign.paths, "save_dir", lambda: str(tmp_path))
    monkeypatch.setattr(campaign.gamedata, "validate_installed_version", lambda: None)
    monkeypatch.setattr(campaign.time, "sleep", lambda _: None)
    monkeypatch.setattr(runner, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "step", offline_step)
    monkeypatch.setattr(runner, "Clock", OfflineClock)
    monkeypatch.setattr(session, "Clock", OfflineClock)
    monkeypatch.setattr(session.observe, "country",
                        lambda game: ("大清", {"tag": game.tag}, None, None, game.date))
    def current(game, **kwargs):
        if not game.pid:
            raise BridgeError("process gone")
        return replace(snapshot(tag=game.tag), date=game.date, name="大清")
    monkeypatch.setattr(session.observe, "snapshot", current)
    return Campaign(OfflineGame(tmp_path), "offline", tmp_path)


@pytest.mark.parametrize("lost", ["midmonth", "new_year"])
def test_transport_loss_never_reissues_a_month_and_pairs_december_memory(task, lost):
    task.tools.lost = lost
    task.run("new", until=Date(1837, 1, 1))
    assert task.tools.decisions == [f"1836.{m}.1" for m in range(1, 13)]
    assert task.data["recoveries"] == task.data["errors"] == 1
    assert task.data["status"] == "milestone" and task.data["months"] == 12
    assert task.tools.paused
    record = task.data["checkpoints"][-1]
    control = load_json(task.folder / record["control"])
    assert control["last_date"] == "1837.1.1"
    assert control["memory"]["blocked"]["probe"] == 1836 * 12 + 12
    assert control["memory"]["advance_to"] is None
    assert control["memory"]["last_step_date"] is None
    if lost == "new_year":
        assert task.data["date"] == "1837.1.2"
        with pytest.raises(RecoveryRequired):
            task.check_replacement("latest")
    task.tools.pid = 0
    task.stop_file.touch()
    before = list(task.tools.decisions)
    task.resume()
    assert task.tools.decisions == before
    assert task.sessions.control()["memory"]["blocked"]["probe"] == 1836 * 12 + 12
    assert task.tools.date == Date(1837, 1, 1)


def test_repeated_exit_in_same_month_stops_after_three_disk_restores(task):
    task.tools.lost = "crash"
    with pytest.raises(RecoveryRequired, match="三次恢复失败"):
        task.run("new", until=Date(1838, 1, 1))
    assert task.tools.crashes == 4
    assert task.data["recoveries"] == 3
    assert task.data["status"] == "blocked"
    assert task.tools.actions.count("autosave") == 3


def test_lost_write_with_dead_process_never_triggers_automatic_replay(task):
    task.tools.lost = "write"
    with pytest.raises(RecoveryRequired, match="未核验"):
        task.run("new", until=Date(1838, 1, 1))
    assert task.data["status"] == "blocked"
    assert task.tools.decisions.count("1837.1.1") == 1
    assert task.sessions.control()["memory"]["unconfirmed"]["key"] == "tax"
    assert task.tools.actions == ["new", "advise"]
    assert Path(task.data["checkpoints"][0]["path"]).is_file()



@pytest.mark.parametrize("fails", [1, 2, 3])
@pytest.mark.parametrize("terminal", [False, True])
def test_lost_final_read_does_not_lose_a_month_or_repeat_actions(task, monkeypatch, fails, terminal):
    import json
    from scripts.campaign_report import report

    day = Date(1936, 1, 1) if terminal else Date(1836, 4, 1)
    original = runner.observe.snapshot
    attempts = []

    def lose_final(game, **kwargs):
        if game.date == day and len(attempts) < fails:
            attempts.append(game.date)
            raise BridgeError("only the final snapshot reply was lost")
        return original(game, **kwargs)

    monkeypatch.setattr(runner.observe, "snapshot", lose_final)
    if terminal:
        write_save(task.logs / "terminal.v3", "1935.12.1")
        task.run("load", source="terminal")
        assert task.data["status"] == "finished"
        assert task.data["metrics"]["date"] == "1936.1.1"
        assert task.data["last_save"] == "v3mcp_offline_1936"
    else:
        task.run("new", until=Date(1837, 1, 1))
        assert task.data["status"] == "milestone"
    expected = 1 if terminal else 12
    assert len(task.tools.decisions) == len(set(task.tools.decisions)) == expected
    assert len(attempts) == fails
    assert task.data["snapshot_retries"] == min(fails, 2)
    assert task.data.get("recovered_endpoints", 0) == int(fails == 3)
    records = [json.loads(l) for l in (task.folder / "months.jsonl").read_bytes().splitlines()]
    target, = [r for r in records if r.get("end") == str(day)]
    assert target["metrics"]["date"] == str(day)
    if fails == 3:
        assert len(records) == expected + 1
        assert not target["actions"] and not target["receipts"] and target["endpoint_recovered"]
        assert any("结束读回失败" in r["stopped"] for r in records)
    result = report(task.label, expected, logs=task.logs)
    assert result["completed_months"] == result["months"] == task.data["months"] == expected
    assert result["window_complete"] and not result["discontinuities"]
    assert len(result["interruptions"]) == int(fails == 3)



@pytest.mark.parametrize("changed", ["none", "pid", "advance", "unconfirmed"])
def test_failed_first_preview_resumes_only_original_untouched_game(task, monkeypatch, changed):
    original = task.tools.advise

    def interrupted():
        original()  # The read-only preview has already bound the session.
        raise BridgeError("no preview receipt")

    monkeypatch.setattr(task.tools, "advise", interrupted)
    with pytest.raises(BridgeError):
        task.run("new", until=Date(1837, 1, 1))
    assert task.data["status"] == "blocked" and task.data["pending_opening"]
    assert task.tools.actions.count("new") == 1 and not task.tools.decisions
    monkeypatch.setattr(task.tools, "advise", original)
    if changed == "pid":
        task.tools.pid += 1
    elif changed == "advance":
        task.tools.date = task.tools.date.next_month()
    elif changed == "unconfirmed":
        task.sessions.memory.unconfirmed = {"key": "unknown"}
        task.sessions._save()
    worker = Campaign(task.tools, task.label, task.logs)
    if changed == "none":
        worker.run("resume")
        assert worker.data["status"] == "milestone" and "pending_opening" not in worker.data
        assert task.tools.decisions == [f"1836.{m}.1" for m in range(1, 13)]
    else:
        with pytest.raises(RecoveryRequired):
            worker.run("resume")
        assert not task.tools.decisions
    assert task.tools.actions.count("new") == 1


def test_partial_tail_does_not_use_prior_receipt_for_manual_reconciliation(task):
    task.folder.mkdir(parents=True, exist_ok=True)
    (task.folder / "months.jsonl").write_bytes(b'{"start":"1836.1.1"}\n{"start":"1836.')
    with pytest.raises(RecoveryRequired, match="禁止重放"):
        task.last_report()
