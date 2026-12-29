"""Reconstruct a pre-offset campaign from synthetic, append-only local observations."""
from copy import deepcopy
import hashlib
import json

import pytest

from agent.campaign import Date, active_log_lines, signature
from agent.legacy_history import resolve_history
from scripts.campaign_report import report


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def write_lines(path, rows):
    path.write_bytes(b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\r\n" for r in rows))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(logs, *, months=24):
    folder = logs / "campaigns" / "case"
    folder.mkdir(parents=True)
    state = dict(first="1836.1.1", date="1838.1.1", label="case", session="abc", tag="CHI",
                 country="大清", version="1.15.3", checkpoints=[], reconciled=[])
    history, fiscal, worker = [], [], []
    fiscal.append(dict(date="1890.1.1", label="another", cadence="monthly", money=-900))

    def log(message):
        worker.append("04:10:30 case " + message)

    def metrics(day, serial):
        return dict(date=day, population=10000 + serial, construction=50, construction_used=50,
                    queue_government=2, queue_private=1, sol=8, gdp=100000 + serial, money=20000 + serial,
                    balance=-10, income=100, expenses=110, bureaucracy=50, investment_pool=500,
                    law_keys={"trade": "old"}, tax_level="Low", researching="sample")

    def save(row, n, copy):
        day = row["date"]
        year = day.split(".")[0]
        annual = dict(row, country="大清", tag="CHI", laws=row["law_keys"])
        write(folder / f"year-{year}.json", annual)
        cp = dict(game_date=day, name="大清", save=f"v3mcp_case_{year}" if copy else "autosave",
                  sha256=hashlib.sha256(day.encode()).hexdigest(), version=state["version"],
                  signature=signature(annual), session="abc", generation=f"gen-{year}", paused=True)
        write(folder / f"save-{year}.json", cp)
        side = folder / f"control-{year}.json"
        write(side, dict(id="abc", schema=1, generation=cp["generation"], tag="CHI", operation=None,
                         last_date=day, memory=dict(label="case", last_observed_date=day, pm_offset=n,
                                                   outcome_counts=dict(build=dict(applied=n)))))
        cp.update(control=side.name, control_hash=digest(side))
        state["checkpoints"].append(cp)
        log(f"已核验存档 {cp['save']} {day} {cp['sha256'][:12]}")

    def attempt(start, serial, failed=False, unknown=False):
        day = Date.parse(start["date"])
        end = start if failed or unknown else metrics(str(day.next_month()), serial)
        status = "出错：BridgeError: lost clock" if failed else "出错：ExecutionUncertain" if unknown else "已走满 1 个月"
        row = dict(start=str(day), end=end["date"], metrics=end, seconds=3, stopped=status,
                   log=[], actions=dict(build=dict(applied=1)), receipts=[])
        if unknown:
            row["actions"] = {"set_institution": {"unknown": 1}}
            row["receipts"] = [dict(date=str(day), kind="set_institution", id="education", status="unknown")]
        log(f"{day} → {end['date']}  GDP {end['gdp']}  建造 50/50  生活 8  周结余 -10  行政 50  3s")
        samples = [("monthly", start), ("weekly", dict(start, date=f"{day.year}.{day.month}.7"))]
        if unknown:
            samples = [("final", start)]  # The interrupted attempt has no independent weekly observation.
        elif not failed:
            samples.append(("final", end))
        for cadence, data in samples:
            fiscal.append(dict(data, cadence=cadence, label="case"))
            row["log"].append(f"  财政[{data['date']}/{cadence}] income=100 expenses=110 balance=-10 "
                              f"money={data['money']:,} credit_left=555")
        history.append(row)
        return end

    opening = metrics(state["first"], 0)
    for n in range(1, months + 1):
        if n == 13:
            save(opening, 12, True)
            old = opening
            for i in range(3):
                old = attempt(old, -500 - i)
            attempt(old, -600, failed=True)
            log("连接中断 出错：BridgeError: lost clock")
            log("从 v3mcp_case_1837 回到 1837.1.1")
            opening = dict(opening, gdp=opening["gdp"] + 7)
        if n == 26:
            attempt(opening, 0, unknown=True)
            state["reconciled"].append(dict(date=opening["date"], item="education", status="applied"))
        opening = attempt(opening, n)
        if n == 24:
            save(opening, n, False)
    state.update(date=opening["date"], months=months, status="finished" if months == 1200 else "playing")
    write(folder / "status.json", state)
    write_lines(folder / "months.jsonl", history)
    write_lines(logs / "fiscal.jsonl", fiscal)
    (folder / "worker.log").write_bytes(("\r\n".join(worker) + "\r\n").encode())
    return folder, state, history, fiscal


def test_verified_1200_month_timeline_is_a_view_and_keeps_real_interruption(tmp_path):
    folder, state, monthly, fiscal = fixture(tmp_path, months=1200)
    original = deepcopy(state)
    inputs = {p: digest(p) for p in tmp_path.rglob("*") if p.is_file()}
    selected = resolve_history(folder, state)
    assert selected == resolve_history(folder, selected)
    assert len(list(active_log_lines(folder / "months.jsonl", selected))) == len(monthly) - 4
    assert len(list(active_log_lines(tmp_path / "fiscal.jsonl", selected, stream="fiscal"))) == len(fiscal) - 11
    result = report("case", 1200, tmp_path)
    assert result["window_complete"] and result["timeline"]["observed_months_verified"]
    assert result["timeline"]["matched_endpoints"] == result["monthly_records"] == result["completed_months"] == 1200
    assert result["attempts"] == 1201 and result["same_month_resumptions"] == ["1838.2.1"]
    assert result["timeline"]["initially_unknown"][0]["readback"] == "applied"
    assert result["timeline"]["unresolved_count"] == 0
    assert result["outcomes"]["build"] == {"applied": 1200}
    assert result["minimum_cash"] == 20000
    proof = result["restores"][0]["legacy_evidence"]
    assert proof["checkpoint_gdp"] + 7 == proof["reloaded_gdp"]
    assert proof["excluded_months"] == 3 and proof["excluded_attempts"] == 4
    assert proof["excluded_fiscal"] == {"monthly": 4, "weekly": 4, "final": 3}
    assert "BridgeError" in proof["interruption"] and "ExecutionUncertain" in result["interruptions"][0]
    assert state == original and all(digest(p) == expected for p, expected in inputs.items())


def test_early_cut_and_active_tail_use_the_correct_side_of_the_reload(tmp_path):
    folder, state, _, _ = fixture(tmp_path)
    for path in (folder / "months.jsonl", tmp_path / "fiscal.jsonl", folder / "worker.log"):
        with path.open("ab") as stream:
            stream.write(b'{"still_being_written":"\xe4')
    result = report("case", 1200, tmp_path)
    assert not result["window_complete"] and result["timeline"]["matched_endpoints"] == 24
    assert report("case", 12, tmp_path)["end"]["gdp"] == 100012
    assert report("case", 12, tmp_path, from_year=1837)["start"]["gdp"] == 100019
    assert "restores" not in state


@pytest.mark.parametrize("bad", ["missing_log", "extra_restore", "worker_gdp", "wrong_label", "mismatched_archive",
                                  "year", "control_hash", "later_action_counts", "fiscal_final", "reload_population",
                                  "extra_week", "extra_month", "false_error", "same_process"])
def test_missing_or_conflicting_evidence_never_rewrites_history(tmp_path, bad):
    folder, state, history, fiscal = fixture(tmp_path)
    worker = folder / "worker.log"
    text = worker.read_text(encoding="utf8")
    if bad == "missing_log":
        text = ""
    if bad == "extra_restore":
        text += "04:11:05 case 从 v3mcp_case_1837 回到 1837.1.1\n"
    if bad == "wrong_label":
        text = text.replace("case 从", "other 从")
    if bad == "worker_gdp":
        text = text.replace("GDP 100013", "GDP 999999")
    worker.write_text(text, encoding="utf8")
    if bad == "mismatched_archive":
        state["checkpoints"][0]["sha256"] = "0" * 64
    if bad == "same_process":
        cp = state["checkpoints"][1]
        cp["generation"] = state["checkpoints"][0]["generation"]
        side = folder / cp["control"]
        write(side, dict(json.loads(side.read_text(encoding="utf8")), generation=cp["generation"]))
        cp["control_hash"] = digest(side)
        write(folder / "save-1838.json", cp)
    if bad == "year":
        year = folder / "year-1837.json"
        write(year, dict(json.loads(year.read_text(encoding="utf8")), money=0))
    if bad in ("control_hash", "later_action_counts"):
        later = state["checkpoints"][1]
        side = folder / later["control"]
        control = json.loads(side.read_text(encoding="utf8"))
        control["memory"]["outcome_counts"]["build"]["applied"] += 4
        write(side, control)
        if bad == "later_action_counts":
            later["control_hash"] = digest(side)
    if bad == "fiscal_final":
        fiscal[-1]["population"] += 1
    if bad == "reload_population":
        fiscal[48]["population"] += 5
    if bad == "extra_week":
        fiscal.insert(46, fiscal[46])
    if bad == "extra_month":
        history.insert(16, history[16])
    if bad == "false_error":
        history[15]["stopped"] = "主动停止"
    write_lines(folder / "months.jsonl", history)
    write_lines(tmp_path / "fiscal.jsonl", fiscal)
    write(folder / "status.json", state)
    with pytest.raises(ValueError, match="回退"):
        report("case", 24, tmp_path)


def test_explicit_modern_offsets_take_precedence(tmp_path):
    folder, state, *_ = fixture(tmp_path)
    active = resolve_history(folder, state)
    active["restores"][0].pop("legacy_evidence")
    (folder / "worker.log").write_text("old console not archived", encoding="utf8")
    assert resolve_history(folder, active) == active
