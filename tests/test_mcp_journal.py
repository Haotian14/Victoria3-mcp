"""Stable journal identities and acknowledgements in the existing MCP adapter."""
from agent.actions import Actions, ActionStatus, JOURNAL, JE_BUTTONS, JE_BARS, JE_OUTCOMES, DECISIONS


class JournalBridge:
    def __init__(self):
        self.entries = [("5", "士大夫请愿通过反罢工法。", 239), ("301", "军队请愿通过职业军队。", 360)]
        self.executed = []

    def rows(self, lst, fields, path=None):
        if lst == JOURNAL:
            def values(uid, status, days):
                item = {"JournalEntry.GetIDString":uid, "JournalEntry.GetType.GetKey":"je_government_petition",
                        "JournalEntry.GetTimeoutDaysLeft":str(days), "JournalEntry.GetStatusDesc":status,
                        "JournalEntry.GetName":"政府请愿", "JournalEntry.CanTimeOut":"1", "JournalEntry.IsActive":"1"}
                return [item.get(f,"0") for f in fields]
            return [values(*r) for r in self.entries]
        if lst == JE_BUTTONS:
            return [[{"ScriptedButton.GetName":"申请延期", "IsValid(ScriptedButton.ExecuteEffect)":"1"}.get(f,"0")
                     for f in fields]]
        if lst == JE_OUTCOMES:
            return [["通过请愿法律", "奖励", "0", "0"]]
        if lst in (JE_BARS, DECISIONS):
            return []
        raise AssertionError(lst)

    def read(self, text, path):
        assert text == "[IsValid(ScriptedButton.ExecuteEffect)]"
        return "1"

    def exec(self, command, path):
        assert command == "Execute(ScriptedButton.ExecuteEffect)"
        self.executed.append(path)
        i = path[0][1]
        key, title, days = self.entries[i]
        self.entries[i] = (key, title, days + 1095)
        self.entries.reverse()


def test_journal_tracks_duplicate_keys_and_pinpoints_the_extended_instance(monkeypatch):
    a = Actions(JournalBridge())
    monkeypatch.setattr(a, "_signature", lambda: {})
    data = a.journal()
    assert data["complete"] and len(data["journal_entries"]) == 2
    first = data["journal_entries"][0]
    assert first["instance_id"] == "5" and first["timeout_days"] == "239"
    assert first["status"] == "士大夫请愿通过反罢工法。"
    assert first["outcomes"][0]["effect"] == "奖励"
    assert a.press_button(first["key"], "申请延期").status == ActionStatus.BLOCKED
    assert a.press_button(first["key"], "申请延期", "404").status == ActionStatus.BLOCKED
    assert not a.b.executed
    receipt = a.press_button(first["key"], "申请延期", "5")
    assert receipt.status == ActionStatus.APPLIED
    assert receipt.before["timeout"] == "239" and receipt.after["timeout"] == "1334"
    assert len(a.b.executed) == 1


def test_new_weekly_entry_refreshes_once_without_reopening_normal_construction(monkeypatch):
    from agent import gamedata, observe, runner
    from agent.game import Date
    from agent.strategy import journal, plan
    from pipeline_support import world, snapshot
    from test_strategy import _row
    s = snapshot(tag="CHI", authority=1000, balance=10000, fragile_unity=4)
    memory = runner.Memory()
    initial = world(s, journal={"complete": True, "journal_entries": []})
    monthly = plan.prepare(gamedata.get(), initial, memory)
    journal.record(memory, monthly)
    s.date = Date(1836, 1, 8)
    st = observe.StateRow(0, 31, "州", 150, 50, 10, 15000000, 0, unemployed=50000)
    st.buildings["building_logging_camp"] = _row("building_logging_camp", 2)
    s.states = [st]
    entry = dict(key="je_krakatoa", instance_id="88", timeout_days=130,
                 bars=[dict(name="气温恢复", value=100, max=150)])
    alert = world(s, journal={"complete":True, "journal_entries":[entry]})
    calls = []
    monkeypatch.setattr(observe, "country", lambda b: (s.name,s.country,s.tax_level,None,s.date))
    monkeypatch.setattr(Actions, "events", lambda self: [])
    monkeypatch.setattr(Actions, "journal_index", lambda self: [entry])
    monkeypatch.setattr(runner, "record_fiscal", lambda *args: None)
    monkeypatch.setattr(runner.perception, "capture", lambda _, urgent: calls.append(urgent) or alert)
    def never_send(*args):
        raise AssertionError("不得在周中重新执行月度计划")
    monkeypatch.setattr(runner, "execute", never_send)
    runner.monitor(None, memory, lambda _: None)
    runner.monitor(None, memory, lambda _: None)
    assert calls == [False]
    assert len(memory.journal_updates) == 1
    assert memory.journal_updates[0]["review"]["entries"][0]["instance_id"] == "88"
    assert memory.journal["last_complete"] == "1836.1.1"


def test_extract_rank_only_from_verified_visible_tail():
    from agent.observe import ranking
    assert ranking("tooltip-data-123== \x15v #236\x15!\x15!\x15!") == 236
    assert ranking("#1") == 1
    for invalid in ("", None, "not available", "\x01error #2", "13.5", "#0", "identifier#13", "xx #42 other"):
        assert ranking(invalid) is None


def test_embassy_count_uses_directed_effective_treaties_once():
    class Bridge:
        def rows(self, name, fields, paths=None):
            if paths is None:
                return [["协议甲", "法国", "大清"], ["协议乙", "大清", "云南"]]
            if paths[0][1] == 0:
                return [["1", "CHI"], ["1", "CHI"], ["0", "FRA"]]
            return [["1", "YUN"]]
    assert Actions(Bridge()).embassy_count("CHI") == 1
    assert Actions(Bridge()).embassy_count("GBR") == 0


def test_journal_does_not_turn_an_unreadable_entry_into_an_empty_complete_scan():
    class Incomplete(JournalBridge):
        def rows(self, lst, fields, path=None):
            rows = super().rows(lst, fields, path)
            if lst == JOURNAL:
                rows[0][0] = "\x01unsupported"
            return rows
    result = Actions(Incomplete()).journal()
    assert result["complete"] is False
    assert [e["instance_id"] for e in result["journal_entries"]] == ["301"]
