"""Offline campaign decision snapshots. Test data never comes from a running game."""
from dataclasses import FrozenInstanceError, replace
import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import actions, bridge, campaign_history, gamedata, observe, replay
from agent.game import Date
from agent.memory import Memory
from agent.strategy import plan
from scripts import campaign_replay as cli
from test_reform_planning import available


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("replay must not create a bridge, observe the game, launch, or execute")

    from agent import executor, game, perception
    monkeypatch.setattr(bridge.Bridge, "__init__", forbidden)
    monkeypatch.setattr(bridge.Bridge, "_request", forbidden)
    monkeypatch.setattr(actions.Actions, "__init__", forbidden)
    monkeypatch.setattr(game, "launch", forbidden)
    monkeypatch.setattr(gamedata, "validate_installed_version", forbidden)
    monkeypatch.setattr(perception, "capture", forbidden)
    monkeypatch.setattr(executor, "execute", forbidden)
    monkeypatch.setattr(executor, "send", forbidden)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    directory = tmp_path / "campaigns" / "offline"
    directory.mkdir(parents=True)
    monkeypatch.setattr(cli, "LOGS", tmp_path)
    status(directory)
    return directory


def status(folder, **values):
    content = dict(label=folder.name, tag="CHI", date="1921.4.1", version=gamedata.get().version)
    (folder / "status.json").write_text(json.dumps({**content, **values}), encoding="utf-8")


def scenario(day=Date(1921, 1, 1)):
    snap, law = available()
    snap.date = day
    paths = [("TEMPORARY_UI_PATH", 999)]
    law.path = paths
    snap.laws[law.group].path = paths
    snap.companies = observe.CompanyInfo(["company_basic_food"], [])
    snap.taxed_goods = {"tea", "services"}
    snap.institution_details = {"教育": observe.InstitutionRow("教育", 1, 0, 5, 0., 1., [1], False)}
    snap.institutions = ["教育"]
    snap.journal_keys = {"je_unlisted_test"}
    snap.states[0].tax_capacity_mult = 1.2
    snap.states[0].uncollected_tax_amount = 7453.2
    snap.states[0].taxation_revenue = 842.1
    snap.states[0].decrees = ("促进社会流动",)
    for row in snap.states[0].buildings.values():
        row.path = paths
        row.wages_expense = 134.53
        row.tolls_paid = 1.35
    snap.states[1].tax_capacity = None
    w = observe.WorldSnapshot.capture(
        snap, laws=snap.laws, options=[law], wars=[], plays=[], research_queue=(),
        researched={"manufacturies", "central_archives", "centralization"},
        technology_spread={"railways": 1.34}, partner_ranks={"RUS": 7},
        partner_relations={"RUS": 50}, embassy_requests=[dict(partner="RUS", status="pending")],
        journal=dict(complete=True, decisions=[], journal_entries=[
            dict(key="je_unlisted_test", instance_id="56", name="尚未识别的日志", active=True)]))
    memory = Memory(pm_offset=1020, diplo_offset=6, law_stall=7, last_tax_change=22131,
                    previous=dict(date="1920.12.1", sol=8.43, radicals=5555, goods=snap.prices,
                                  decrees={"month": 23052, "tag": "CHI", "states": {}},
                                  reform_basis=["law_interventionism", 23052, ["士大夫"]]),
                    failures={"embassy:RUS": 2}, journal=dict(sequence=7, active={}, closed=["OMIT_ME"]),
                    blocked={"trade:wood:Import": 23099}, action_log=[{"command": "OMIT_ME"}],
                    fiscal_history=[{"day": "OMIT_ME"}], history=[dict(date="OMIT_ME")],
                    unconfirmed={"id": "OMIT_ME"}, log=["OMIT_ME"], step_in_progress="OMIT_ME",
                    last_step_result={"not_json": object()}, journal_updates=["OMIT_ME"])
    return w, memory, plan.prepare(gamedata.get(), w, memory)


def archived(folder, day=Date(1921, 1, 1)):
    return replay.record(folder, *scenario(day))


def raw(folder, ref):
    return json.loads(gzip.decompress((folder / ref["file"]).read_bytes()))


def replace_bytes(folder, ref, contents):
    # Only mutate the private temporary fixture to exercise decode failures
    # beyond the digest check. No campaign or working-tree file is involved.
    (folder / ref["file"]).write_bytes(contents)
    return dict(ref, sha256=hashlib.sha256(contents).hexdigest())


def entry(ref, **changes):
    day = Date.parse(ref["date"])
    row = dict(start=str(day), end=str(day.next_month()), replay=ref)
    return json.dumps({**row, **changes}, ensure_ascii=False).encode("utf-8") + b"\n"


def test_record_and_replay_are_lossless_for_policy_inputs_only(folder):
    w, memory, original = scenario()
    ref = replay.record(folder, w, memory, original)
    packed = (folder / ref["file"]).read_bytes()
    assert ref["sha256"] == hashlib.sha256(packed).hexdigest()
    contents = gzip.decompress(packed)
    assert b"TEMPORARY_UI_PATH" not in contents and b"OMIT_ME" not in contents
    payload = json.loads(contents)
    assert not {"counts", "history", "action_log", "fiscal_history", "step_in_progress",
                "last_step_result", "unconfirmed", "log", "journal_updates"} & payload["memory"].keys()
    assert "closed" not in payload["memory"]["journal"]
    assert "rejected" not in payload["plan"]
    frame = replay.load(folder, ref)
    assert frame.memory.pm_offset == 1020 and frame.memory.previous == memory.previous
    assert frame.memory.history == [] and frame.memory.action_log == [] and frame.memory.unconfirmed is None
    assert frame.world.laws[w.options[0].group].path == frame.world.options[0].path == ()
    assert frame.world.igs == w.igs and frame.world.companies == w.companies
    assert frame.world.taxed_goods == w.taxed_goods and frame.world.journal_keys == w.journal_keys
    assert frame.world.researched == w.researched and frame.world.embassy_requests == w.embassy_requests
    assert frame.world.institution_details["教育"].changing is False
    assert frame.world.institution_details["教育"].satisfies(1)
    assert frame.world.states[1].tax_capacity is None
    state = frame.world.states[0]
    assert state.uncollected_tax_amount == 7453.2 and state.tax_capacity_mult == 1.2
    assert state.decrees == ("促进社会流动",)
    assert list(state.buildings) == list(w.states[0].buildings)
    assert all(r.wages_expense == 134.53 and r.path == () for r in state.buildings.values())
    with pytest.raises(FrozenInstanceError):
        state.tax_capacity_mult = 2
    with pytest.raises(TypeError):
        frame.world.embassy_requests[0]["status"] = "active"
    result = replay.compare(frame)
    assert result["identical"] and result["before_count"] == result["after_count"] > 0
    assert result["original"] == result["current"] == replay.summarize(original)
    assert replay.compare(frame) == result
    assert memory.log == ["OMIT_ME"] and w.options[0].path


def test_fallback_keeps_only_effective_prior_month(folder):
    w, m, _ = scenario()
    m.previous = {}
    m.history = [dict(date="1910.1.1", sol=5), dict(date="1920.12.1", sol=8.6, private="OMIT_ME"),
                 dict(date=str(w.date), sol=2)]
    p = plan.prepare(gamedata.get(), w, m)
    frame = replay.load(folder, replay.record(folder, w, m, p))
    assert frame.memory.history == []
    assert frame.memory.previous == dict(date="1920.12.1", sol=8.6)
    assert replay.compare(frame)["identical"]


def test_missing_additive_observations_are_unknown_not_false_or_empty(folder):
    ref = archived(folder)
    data = raw(folder, ref)
    del data["world"]["embassy_requests"]
    del data["world"]["states"][0]["tax_capacity_mult"]
    del data["world"]["institution_details"]["教育"]["changing"]
    ref = replace_bytes(folder, ref, gzip.compress(json.dumps(data).encode()))
    frame = replay.load(folder, ref)
    assert frame.world.embassy_requests is None
    assert frame.world.institution_details["教育"].changing is None
    assert frame.world.states[0].tax_capacity_mult is None
    assert replay.compare(frame)["date"] == ref["date"]


@pytest.mark.parametrize("invalid", [
    "checksum", "version", "ambiguous_version", "wrong_day", "tag", "game_version", "foreign_folder",
    "malformed_gzip", "duplicated_field", "infinite", "wages", "class", "ui_path", "unknown_memory",
    "build_key", "wrong_field", "wrong_type", "wrong_date",
])
def test_unsafe_incomplete_or_mismatched_snapshots_are_rejected(folder, invalid):
    ref = archived(folder)
    data = raw(folder, ref)
    world = data["world"]
    row = next(iter(world["states"][0]["buildings"].values()))
    if invalid == "checksum":
        ref["sha256"] = "f" * 64
    elif invalid == "version":
        ref["version"] = 123
    elif invalid == "ambiguous_version":
        ref["version"] = True
    elif invalid == "wrong_day":
        ref["date"] = "1921.1.2"
    elif invalid == "tag":
        ref["tag"] = "GBR"
    elif invalid == "malformed_gzip":
        ref = replace_bytes(folder, ref, b"not gzip")
    elif invalid == "duplicated_field":
        ref = replace_bytes(folder, ref, gzip.compress(b'{"version":1,"version":1}'))
    else:
        if invalid == "game_version":
            data["game_version"] = "1.13.11"
        elif invalid == "foreign_folder":
            data["label"] = "another"
        elif invalid == "infinite":
            row["wages_expense"] = float("inf")
        elif invalid == "wages":
            del row["wages_expense"]
        elif invalid == "class":
            row["__class__"] = "agent.actions.Actions"
        elif invalid == "ui_path":
            row["path"] = [["State.AccessBuildings", 0]]
        elif invalid == "unknown_memory":
            data["memory"]["unconfirmed"] = {"kind": "event"}
        elif invalid == "build_key":
            row["key"] = "another_building"
        elif invalid == "wrong_field":
            data["plan"]["approved"][0]["action_log"] = ["irrelevant"]
        elif invalid == "wrong_type":
            world["states"][0]["buildings"] = []
        elif invalid == "wrong_date":
            world["date"] = "1921.2.31"
        ref = replace_bytes(folder, ref, gzip.compress(json.dumps(data).encode()))
    with pytest.raises(ValueError):
        replay.load(folder, ref)


@pytest.mark.parametrize("name", ["../escape", "sub/file", r"..\escape.gz", r"C:\other.json.gz",
                                  "replay-1921.1.1-abcdef.json.gz", "control-1921.json", None])
def test_metadata_never_selects_an_arbitrary_file(folder, name):
    ref = dict(version=1, file=name, date="1921.1.1", sha256="0" * 64)
    with pytest.raises(ValueError, match="文件名"):
        replay.load(folder, ref)


def test_decompression_is_bounded_before_json_parsing(folder, monkeypatch):
    ref = archived(folder)
    ref = replace_bytes(folder, ref, gzip.compress(b" " * 2048))
    monkeypatch.setattr(replay, "_LIMIT", 256)
    with pytest.raises(ValueError, match="过大"):
        replay.load(folder, ref)


def test_record_cannot_overwrite_a_prior_same_day_decision_or_encode_live_objects(folder, monkeypatch):
    w, memory, approved = scenario()
    first = archived(folder)
    first_path = folder / first["file"]
    initial = first_path.read_bytes()
    second = archived(folder)
    assert first["file"] != second["file"]
    suffix = first["file"].rsplit("-", 1)[1].split(".")[0]
    monkeypatch.setattr(replay, "uuid4", lambda: SimpleNamespace(hex=suffix))
    with pytest.raises(FileExistsError):
        replay.record(folder, w, memory, approved)
    assert first_path.read_bytes() == initial
    with pytest.raises(TypeError):
        replay.record(folder, {}, memory, approved)
    with pytest.raises(TypeError):
        replay.record(folder, w, object(), approved)
    with pytest.raises(TypeError):
        replay.record(folder, w, memory, object())
    with pytest.raises(ValueError):
        replay.record(folder, replace(w, prices={"wood": {"buy": float("nan")}}), memory, approved)


def test_changes_preserve_original_reasons_and_budget_deltas(folder):
    w, memory, original = scenario()
    assert len(original.approved) >= 3
    first, second, third, *rest = original.approved
    altered = replace(first, decision=replace(first.decision, why="原决策依据"))
    historical = replace(original, approved=[second, altered, replace(third, key="obsolete"), *rest],
                         ledger={**original.ledger, "projected_balance": original.ledger["projected_balance"] - 17})
    sample = replay.load(folder, replay.record(folder, w, memory, historical))
    diff = replay.compare(sample)
    assert not diff["identical"] and diff["order_changed"]
    assert diff["added"][0]["id"] == third.key and diff["removed"][0]["id"] == "obsolete"
    assert diff["changed"][0]["before"]["why"] == "原决策依据"
    assert diff["changed"][0]["fields"] == ["why"]
    assert diff["budget"]["projected_balance"]["delta"] == pytest.approx(17.)


def test_cli_verifies_physical_rows_and_skips_only_rolled_back_records(folder, capsys):
    discarded = entry(dict(archived(folder), sha256="invalid"))
    current = archived(folder)
    journal = folder / "months.jsonl"
    journal.write_bytes(discarded + entry(current) + b'{"start":')
    status(folder, restores=[{"months": [0, len(discarded)]}])
    result = cli.report("offline", 1921)
    assert result["count"] == 1 and result["changed"] == 0
    assert result["snapshots"][0]["file"] == current["file"]
    assert cli.main(["--label", "offline", "--year", "1921", "--month", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == result | {"month": 1}
    assert cli.main(["--label", "offline", "--year", "1921"]) == 0
    assert "计划一致" in capsys.readouterr().out
    status(folder, restores=[{"months": [0, len(discarded) - 1]}])
    with pytest.raises(ValueError, match="回退区间"):
        cli.report("offline", 1921)


def test_older_reload_does_not_block_newer_replays_but_rewinding_past_one_does(folder):
    old = b'{"start":"1911.10.1","end":"1911.11.1"}\n{"start":"1911.1.1","end":"1911.2.1"}\n'
    selected = entry(archived(folder))
    journal = folder / "months.jsonl"
    journal.write_bytes(old + selected)
    assert cli.report("offline", 1921)["count"] == 1
    journal.write_bytes(old + selected + old)
    with pytest.raises(ValueError, match="记录回退"):
        cli.report("offline", 1921)


def test_preexisting_logs_and_unreferenced_files_are_not_fabricated_inputs(folder, capsys):
    archived(folder)
    (folder / "months.jsonl").write_bytes(b'{"start":"1921.1.1","end":"1921.2.1"}\n')
    assert cli.main(["--label", "offline", "--year", "1921"]) == 1
    assert "没有可回放" in capsys.readouterr().err
    assert cli.main(["--label", "../escape", "--year", "1921"]) == 2


def test_trigger_captures_once_in_january_or_for_new_journal_instances(folder):
    for when, ids, expected in ((Date(1921, 1, 2), ["one"], True),
                                (Date(1921, 2, 1), ["one"], False),
                                (Date(1921, 2, 1), ["one", "two"], True)):
        w, memory, p = scenario(when)
        memory.previous["journal_ids"] = ["one"]
        with campaign_history.capture_decision(folder) as report:
            campaign_history.record_decision(w, memory, replace(p, interrupt="event"), ids)
            assert not report
            campaign_history.record_decision(w, memory, p, ids)
            campaign_history.record_decision(w, memory, p, ids)
        assert ("replay" in report) is expected
        if expected:
            assert replay.load(folder, report["replay"]).world.date == when
    assert len(list(folder.glob("*.json.gz"))) == 2


def test_an_archived_action_is_data_and_is_never_dispatched(folder):
    ref = archived(folder)
    data = raw(folder, ref)
    data["plan"]["approved"][0].update(id="old:command", kind="command",
                                         args=dict(cmd="unknown_command"), why="历史命令")
    ref = replace_bytes(folder, ref, gzip.compress(json.dumps(data).encode()))
    diff = replay.compare(replay.load(folder, ref))
    assert diff["removed"][0]["id"] == "old:command"
    assert diff["removed"][0]["args"] == {"cmd": "unknown_command"}
    assert not any(item["id"] == "old:command" for item in diff["current"]["approved"])


def test_compare_reports_a_changed_config_even_when_decisions_match(folder, monkeypatch):
    frame = replay.load(folder, archived(folder))
    monkeypatch.setitem(replay.cfg(), "_test_replay_input", 19)
    diff = replay.compare(frame)
    assert diff["config_changed"] and diff["identical"]


@pytest.mark.parametrize("which", ["folder", "junction", "snapshot", "status", "months"])
def test_reject_redirected_files_before_opening_them(folder, monkeypatch, which):
    ref = archived(folder)
    (folder / "months.jsonl").write_bytes(entry(ref))
    redirect = {"folder": folder, "junction": folder, "snapshot": folder / ref["file"],
                "status": folder / "status.json", "months": folder / "months.jsonl"}[which]
    attr = "is_junction" if which == "junction" else "is_symlink"
    original = getattr(Path, attr)
    monkeypatch.setattr(Path, attr, lambda path: path == redirect or original(path))
    with pytest.raises(ValueError):
        cli.report("offline", 1921)
    if redirect == folder:
        with pytest.raises(ValueError):
            replay.record(folder, *scenario())


@pytest.mark.parametrize("issue", ["label", "tag", "version", "time", "reference_date"])
def test_cli_rejects_mismatched_campaign_and_physical_record(folder, issue):
    ref = archived(folder)
    options = {"label": dict(label="other"), "tag": dict(tag="FRA"), "version": dict(version="1.13.11"),
               "time": dict(date="1920.11.30"), "reference_date": {}}[issue]
    status(folder, **options)
    (folder / "months.jsonl").write_bytes(entry(ref, start="1921.1.2") if issue == "reference_date" else entry(ref))
    with pytest.raises(ValueError) as exc:
        cli.report("offline", 1921)
    assert not isinstance(exc.value, cli.NoReplay)


def test_same_date_retries_and_new_journal_months_have_distinct_verified_receipts(folder):
    early, resumed = archived(folder), archived(folder)
    new_case = archived(folder, Date(1921, 3, 1))
    (folder / "months.jsonl").write_bytes(entry(early, end=early["date"]) + entry(resumed) + entry(new_case))
    full = cli.report("offline", 1921)
    assert [r["file"] for r in full["snapshots"]] == [r["file"] for r in (early, resumed, new_case)]
    assert cli.report("offline", 1921, month=1)["count"] == 2
    assert cli.report("offline", 1921, month=3)["count"] == 1
    with pytest.raises(cli.NoReplay):
        cli.report("offline", 1921, month=2)
