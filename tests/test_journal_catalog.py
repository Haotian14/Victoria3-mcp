"""Check the bundled 1.15.3 index without a game installation or live session."""
from collections import Counter
import json
import re

import pytest

from agent import pdx
from tools import extract_journal as extract


@pytest.fixture(scope="module")
def catalog():
    return json.loads(extract.OUTPUT.read_text(encoding="utf-8"))


def assert_tree(tree):
    assert isinstance(tree, list)
    for key, op, value in tree:
        if key is None:
            assert op is None
        else:
            assert isinstance(key, str) and op in {"=", "?=", "==", "!=", "<", ">", "<=", ">="}
        if isinstance(value, list):
            assert_tree(value)
        else:
            assert isinstance(value, str)


def test_all_1153_entries_and_references(catalog):
    entries, buttons, bars = (catalog[k] for k in ("entries", "buttons", "progress_bars"))
    assert (len(entries), len(buttons), len(bars)) == (449, 269, 61)
    assert {k for k in entries if not k.startswith("je_")} == {
        "central_america_falls_apart", "ragamuffin_war", "ragamuffin_war_minors", "slave_owner_paranoia"}
    assert {k for k, v in entries.items() if not v["outcomes"]} == {
        "je_colonial_administration", "je_spain_glorious_revolution_dummy"}
    button_refs = [ref for item in entries.values() for ref in item["scripted_button"]]
    bar_refs = [ref for item in entries.values() for ref in item["scripted_progress_bar"]]
    assert len(button_refs) == 289 and set(button_refs) == buttons.keys()
    assert len(bar_refs) == 73 and set(bar_refs) == bars.keys() - {"neg_taxes_progress_bar"}
    for section in (entries, buttons, bars):
        for key, obj in section.items():
            assert obj["name"] and obj["name"] != key
            assert not re.search(r"[\[\]$#@]", obj["name"])
    for item in entries.values():
        assert item["group"]
        for key in extract.ENTRY_FIELDS - {"progressbar"}:
            if isinstance(item.get(key), list):
                assert_tree(item[key])
        for field in ("modifiers_while_active", "scaling_modifiers_while_active"):
            for group in item.get(field, []):
                assert_tree(group)
    for item in buttons.values():
        assert_tree(item["effect"])
        for key in ("visible", "possible", "cooldown", "selected"):
            if key in item:
                assert_tree(item[key])
    for item in bars.values():
        assert float(item["min_value"]) <= float(item["start_value"]) <= float(item["max_value"])
        for key in ("weekly_progress", "monthly_progress", "yearly_progress"):
            if key in item:
                assert_tree(item[key])


def test_all_1153_outcomes_preserve_distinct_flags_and_options(catalog):
    outcomes = [row for entry in catalog["entries"].values() for row in entry["outcomes"]]
    assert len(outcomes) == 927
    assert Counter(tuple(item["flags"]) for item in outcomes) == {
        (): 656, ("hidden", "invalid_outcome"): 170, ("timeout",): 90, ("historical",): 11}
    assert sum(len(row.get("event_options", [])) for row in outcomes) == 103
    assert sum("effect_all_involved" in row for row in outcomes) == 34
    for row in outcomes:
        assert 0 < len(row["goal"]) <= 64 and 0 < len(row["summary"]) <= 64
        assert row["kind"] in {"complete", "fail", "timeout", "other"}
        if "timeout" in row["flags"]:
            assert row["kind"] == "timeout" and not row["trigger"]
        if "invalid_outcome" in row["flags"]:
            assert row["kind"] == "other"
        for section in (row, *row.get("event_options", [])):
            for field in ("trigger", "effect", "effect_all_involved"):
                if field in section:
                    assert_tree(section[field])


def test_qing_goals_and_button_effects(catalog):
    entry = catalog["entries"]["je_opium_obsession"]
    assert entry["name"] == "鸦片危机" and entry["timeout"] == "3650"
    assert entry["goal_add_value"] == [["add", "=", "60"]]
    assert entry["scripted_button"] == ["ban_opium_button", "unban_opium_button"]
    complete, fail, timeout = entry["outcomes"]
    assert [row["kind"] for row in (complete, fail, timeout)] == ["complete", "fail", "timeout"]
    assert ["is_at_war", "=", "no"] in complete["trigger"]
    assert fail["trigger"][0][0] == "OR"
    assert ("id", "=", "opium_wars.4") in list(extract.walk(fail["effect"]))
    button = catalog["buttons"]["ban_opium_button"]
    assert ["add_banned_goods", "=", "g:opium"] in button["effect"]
    assert ["NOT", "=", [["has_law_or_variant", "=", "law_type:law_free_trade"]]] in button["possible"]
    unity = catalog["entries"]["je_warlord_china"]
    assert len([node for node in unity["outcomes"][0]["trigger"] if node[0] == "custom_tooltip"]) == 3
    failed = unity["outcomes"][1]
    assert ("var:china_warlord_explosion", "<=", "0") in list(extract.walk(failed["trigger"]))
    assert "中国分裂" in failed["summary"]


def test_competing_outcomes_keep_order_and_independent_bars(catalog):
    entry = catalog["entries"]["je_bolsheviks"]
    assert entry["scripted_progress_bar"] == ["je_bolshevik_bar", "je_menshevik_bar", "je_left_sr_bar"]
    assert [o["kind"] for o in entry["outcomes"]] == ["other", "other", "other", "fail", "other"]
    assert entry["outcomes"][0]["flags"] == ["historical"]
    assert len(catalog["entries"]["je_test_sample"]["outcomes"]) == 6
    scaling = catalog["entries"]["je_state_and_revolution"]["scaling_modifiers_while_active"]
    assert len(scaling) == 2 and scaling[0][0][2] != scaling[1][0][2]
    assert catalog["buttons"]["je_ryukyu_rivalry_reaffirm_suzerainty_button"]["aliases"] == [
        "重申宗主权", "重申朝贡关系"]


def test_legacy_conditions_keep_repeated_keys_operators_and_delayed_effects():
    block = pdx.parse("""
        group = sample
        scripted_button = one scripted_button = two
        complete = { OR = { AND = { level >= 3 level < 7 } NOT = { has_law = xyz } } }
        on_complete = { target ?= { trigger_event = { id = demo.1 days = 7 } } }
        fail = { level <= 0 }
        on_fail = { set_variable = failed }
        on_failed = { change_variable = { name = score subtract = 2 } }
        timeout = { value = 20 if = { limit = { has_variable = extend } add = 10 } }
        on_timeout = { remove_variable = score }
    """)
    item = extract.entry(block, "sample", {"sample": "示例"})
    assert item["scripted_button"] == ["one", "two"] and item["timeout"][1][0] == "if"
    complete, failed, timed = item["outcomes"]
    assert complete["trigger"] == extract.first(block, "complete")
    assert complete["effect"] == extract.first(block, "on_complete")
    assert failed["kind"] == "fail" and failed["trigger"] == [("level", "<=", "0")]
    assert [k for k, _, _ in failed["effect"]] == ["set_variable", "change_variable"]
    assert timed["kind"] == "timeout" and timed["effect"] == [("remove_variable", "=", "score")]


def test_previews_are_never_counted_as_automatic_awards():
    block = pdx.parse("""
        header = je_standard_completion_header
        trigger = { counter != 0 }
        effect = {
            show_as_tooltip = { add_modifier = { name = preview_only } }
            custom_tooltip = { text = feedback remove_variable = expired }
        }
        event_outcome_effect_desc = { header = demo.a effect = { add_radicals = { value = 1 } } }
        event_outcome_effect_desc = { header = demo.b effect = { add_loyalists = { value = 2 } } }
    """)
    row = extract.outcome(block, {})
    assert ("remove_variable", "=", "expired") in list(extract.walk(row["effect"]))
    assert "preview_only" not in str(row) and "add_radicals" not in str(row["effect"])
    assert [option["header"] for option in row["event_options"]] == ["demo.a", "demo.b"]


def test_extractor_rejects_missing_references_and_duplicate_definitions(tmp_path):
    for folder, body in (("journal_entries", "demo = { scripted_button = missing }"),
                         ("scripted_buttons", "action = { name = title effect = {} }"),
                         ("scripted_progress_bars", "bar = { max_value = 100 }")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "test.txt").write_text(body, encoding="utf-8-sig")
    with pytest.raises(ValueError, match="missing"):
        extract.extract_catalog(tmp_path, {})
    (tmp_path / "journal_entries" / "more.txt").write_text("demo = {}", encoding="utf-8")
    with pytest.raises(ValueError, match="demo"):
        extract.extract_catalog(tmp_path, {})
