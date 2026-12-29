"""从本机 Victoria 3 提取日志条目、按钮和进度条的决策数据。

    python tools/extract_journal.py
    python tools/extract_journal.py --check

脚本块沿用 pdx.parse 的顺序三元组 [键, 操作符, 值]。标量保持字符串，
值块递归使用相同格式，无键项前两列为 null。不要用字典覆盖同名条件。
名称和摘要仅作提示。结局判断应读取 trigger，未知脚本需由运行时核实。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from agent import paths, pdx  # noqa: E402
from tools.extract_gamedata import load_localization  # noqa: E402

OUTPUT = ROOT / "src" / "agent" / "data" / "journal_entries.json"

ENTRY_FIELDS = {
    "group", "dlc", "possible", "is_shown_when_inactive", "is_shown_in_lobby", "is_progressing",
    "should_be_involved", "should_show_when_not_involved", "transferable", "can_revolution_inherit",
    "can_deactivate", "timeout", "progressbar", "display_progressbar_as_months",
    "current_value", "goal_add_value", "goal_value", "immediate", "immediate_all_involved",
    "on_weekly_pulse", "on_monthly_pulse", "on_yearly_pulse",
    "on_become_involved_after_activation", "on_no_longer_involved",
}
BUTTON_FIELDS = {"visible", "possible", "effect", "selected", "cooldown", "cost", "autocomplete"}
BAR_FIELDS = {
    "start_value", "min_value", "max_value", "weekly_progress", "monthly_progress", "yearly_progress",
    "is_inverted", "default_green", "default_bad", "marker",
}
LEGACY = {
    "complete": ("complete", ("on_complete",)),
    "fail": ("fail", ("on_fail", "on_failed")),
    "timeout": (None, ("on_timeout",)),
    "other": ("invalid", ("on_invalid",)),
}
METRICS = {
    "level": "等级", "occupancy": "就业率", "weekly_profit": "周利润", "cash_reserves_ratio": "现金储备比例",
    "literacy_rate": "识字率", "government_legitimacy": "合法性", "legitimacy": "合法性", "bureaucracy": "行政力",
    "gdp": "GDP", "count": "数量", "turmoil": "动乱", "average_sol": "生活水平", "civil_war_progress": "内战进度",
    "liberty_desire": "独立倾向", "game_date": "日期", "gold_reserves": "黄金储备",
    "army_size": "陆军规模", "navy_size": "海军规模", "global_country_ranking": "国际排名",
    "market_goods_exports": "市场商品出口量", "highest_secession_progress": "最高分离进度",
    "culture_current_fervor": "文化热情", "total_population_including_subjects_share": "含附属国的人口占比",
    "ig_approval": "利益集团支持度", "appeasement": "满意度", "root.average_sol": "生活水平",
}
SUBJECTS = {
    "has_variable": "条目变量", "has_global_variable": "全局变量", "has_law": "法律", "has_law_or_variant": "法律",
    "is_enacting_law": "立法进展", "has_technology_researched": "科技", "is_building_type": "建筑",
    "has_active_production_method": "生产方式", "has_journal_entry": "关联条目", "has_modifier": "修正",
    "is_banning_goods": "禁运商品", "has_war_with": "交战状态", "is_at_war": "交战状态",
    "has_truce_with": "停战协定", "is_subject": "附属关系", "is_subject_of": "附属关系", "exists": "目标是否存在",
    "is_treaty_port": "条约港", "has_treaty_foreign_investment_rights_with": "外国投资权", "state_region": "地区",
    "is_goal_complete": "进度目标", "country_rank": "国际地位", "institution_investment_level": "机构等级",
    "owner": "所有权", "is_incorporated": "并入状态", "country_has_monarchy_law": "君主制",
    "is_in_government": "执政状态", "is_country_type": "国家类型", "is_country_alive": "国家是否存在",
    "is_player": "玩家控制状态", "import_tariff_level": "进口关税", "is_political_movement_type": "政治运动",
    "company_is_prosperous": "公司繁荣度", "market_goods_cheaper": "商品市场价格", "market_goods_pricier": "商品市场价格",
    "is_power_bloc_leader": "势力集团领袖", "has_revolution": "革命", "is_unification_candidate": "统一候选国",
    "is_on_front": "前线部署", "is_army": "陆军", "is_fully_mobilized": "动员状态",
    "is_powerful": "利益集团势力", "is_marginal": "利益集团势力", "ig_counts_as_marginal": "利益集团势力",
    "has_institution": "机构", "has_commander_order": "指挥官命令", "has_cultural_obsession": "文化偏好",
    "has_all_revolutionary_laws": "革命法律", "country_has_building_group_levels": "建筑组等级",
    "total_country_exports": "总出口额", "can_start_play_against_overlord": "对宗主国发起外交博弈的资格",
    "country_has_springtime_revolution": "革命进展", "strike_goal_complete_trigger": "罢工目标",
    "je_tsarpoints_citizenship_law_improved": "公民权法律",
}


def values(block, key):
    return [value for name, _, value in block if name == key]


def first(block, key, default=None):
    return next((value for name, _, value in block if name == key), default)


def items(block, key):
    """Both repeated fields and anonymous lists occur in the game data."""
    result = []
    for value in values(block, key):
        if isinstance(value, list):
            result.extend(v for name, _, v in value if name is None)
        else:
            result.append(value)
    return result


def walk(block, *, skip=()):
    for key, op, value in block:
        if key in skip:
            continue
        yield key, op, value
        if isinstance(value, list):
            yield from walk(value, skip=skip)


def rules(block):
    """Remove display-only previews. A custom tooltip can also wrap real effects."""
    result = []
    for key, op, value in block:
        if key in {"show_as_tooltip", "popup", "post_notification", "desc", "icon"}:
            continue
        if key in {"custom_tooltip", "custom_tooltip_no_bullet"} and isinstance(value, str):
            continue
        result.append((key, op, rules(value) if isinstance(value, list) else value))
    return result


def select(block, keep):
    result = {}
    for key, _, value in block:
        if key not in keep or key in result:
            continue
        parts = values(block, key)
        if isinstance(value, list):
            # Concatenation keeps all repeated conditions/effects in evaluation order.
            combined = [item for part in parts for item in part]
            if key.startswith(("immediate", "on_")) or key == "effect" or key.endswith("_progress"):
                combined = rules(combined)
            result[key] = combined
        else:
            result[key] = value if len(parts) == 1 else parts
    return result


def short_name(table, key):
    """Resolve short static labels only. Runtime scopes are unknown offline."""
    name = table.get(key, "")
    for _ in range(4):
        if "$" not in name:
            break
        name = re.sub(r"\$([\w.-]+)(?:\|[^$]*)?\$", lambda m: table.get(m[1], "…"), name)

    def expression(match):
        expr = match[1]
        if expr.startswith("concept_"):
            return table.get(expr, "…")
        concept = re.fullmatch(r"Concept\('[^']+',\s*'([^']+)'\)", expr)
        if concept:
            return concept[1]
        target = re.match(r"Get(?:StateRegion|Culture|Goods|Technology|LawType)\('([\w.-]+)'\)", expr)
        return table.get(target[1], "…") if target else "…"

    name = re.sub(r"\[([^\[\]]*)\]", expression, name)
    name = re.sub(r"#!|#[^\s#]+ +|@[\w.-]+!", "", name).replace(r"\n", " ").strip()
    name = re.sub(r"\s+", " ", name).strip(" ：。")
    return name if len(name) <= 40 and name.strip("…") and not re.search(r"[#@$\[\]]", name) else ""


def title(block, key, table):
    name = first(block, "name", key)
    if isinstance(name, list):
        # Some buttons switch label after the first use. Keep all name keys and guards.
        name = next((v for k, _, v in walk(name) if k == "desc" and isinstance(v, str)), key)
    label = short_name(table, name)
    if not label or "…" in label:
        # The concluded name usually has a static version with no live scope.
        label = short_name(table, name + "_concluded") or label
    return label or key


def outcome_kind(header, flags):
    if "timeout" in flags or header == "JOURNAL_ENTRY_TIMEOUT":
        return "timeout"
    if "invalid_outcome" in flags:
        return "other"
    # Several faction-specific endings use the same colours as success or
    # failure. Neither colour nor the historical flag establishes player benefit.
    parts = set(header.split("_"))
    if parts & {"complete", "completion"}:
        return "complete"
    if parts & {"fail", "failure"}:
        return "fail"
    return "other"


def condition_text(block, table, joiner="且"):
    """Only express a conjunction/disjunction if every operand can be named."""
    labels = []
    for key, op, value in block:
        label = ""
        if key in {"text", "desc"}:
            continue
        if isinstance(value, list):
            if key == "custom_tooltip":
                label = short_name(table, first(value, "text"))
                if "…" in label:
                    label = ""
            if not label and key in {"OR", "NOR", "AND", "NAND", "NOT", "scope:journal_entry",
                                     "custom_tooltip", "hidden_trigger", "filter"}:
                label = condition_text(value, table, "或" if key in ("OR", "NOR") else "且")
                if label and key in ("NOT", "NOR", "NAND"):
                    label = f"非（{label}）"
                elif label and key in ("AND", "OR") and len(block) > 1:
                    label = f"（{label}）"
        elif key in METRICS and re.fullmatch(r"-?[\d.]+", value):
            label = f"{METRICS[key]}{op}{value}"
        elif key and op == "=" and value.lower() in ("yes", "no"):
            yes = value.lower() == "yes"
            choices = {"is_goal_complete": ("达到进度目标", "未达进度目标"),
                       "is_at_war": ("处于战争中", "未参战"), "always": ("始终成立", "始终不成立")}
            if key in choices:
                label = choices[key][0 if yes else 1]
            else:
                suffix = "" if yes else "_NOT"
                label = short_name(table, f"TRIGGER_{key.upper()}{suffix}")
        elif op == "=" and key in SUBJECTS:
            target = short_name(table, value.split(":")[-1])
            if target:
                actions = {"exists": "{}存在", "has_truce_with": "与{}停战", "has_war_with": "与{}交战",
                           "has_law": "实行{}", "has_law_or_variant": "实行{}", "has_technology_researched": "已研究{}",
                           "has_journal_entry": "已开启{}", "is_banning_goods": "禁止{}", "has_modifier": "具有修正{}",
                           "is_enacting_law": "正在推行{}", "is_building_type": "建筑为{}", "state_region": "位于{}"}
                if key in actions:
                    label = actions[key].format(target)
        if not label or "…" in label:
            return ""
        labels.append(label)
    return joiner.join(labels)


def goal_text(trigger, table):
    label = condition_text(trigger, table)
    if label and len(label) <= 64:
        return label
    # For scoped, conditional or long expressions give subjects to check. A
    # partial list of predicates would turn negated/optional tests into goals.
    topics = []
    for key, _, value in walk(trigger):
        if not key or key in {"text", "desc"}:
            continue
        topic = METRICS.get(key) or SUBJECTS.get(key)
        if "scripted_bar_progress(" in key:
            topic = "进度条"
        elif key.startswith(("ig:", "s:", "c:", "cu:", "mg:")):
            topic = short_name(table, key.split(":")[-1])
        elif key.startswith(("var:", "scope:journal_entry.var:")):
            topic = "条目变量"
        elif isinstance(value, str) and ("_" in value or ":" in value):
            topic = short_name(table, value.split(":")[-1]) or topic
        if not topic:
            topic = short_name(table, "concept_" + key)
        if topic and len(topic) <= 14 and "…" not in topic and topic not in topics:
            topics.append(topic)
    if topics:
        return "核对" + "、".join(topics[:4])
    return "按条目专属条件核验"


def effect_text(effect, table):
    events, changes = [], []
    for key, _, value in walk(effect, skip={"limit", "trigger", "filter", "chance"}):
        if key == "trigger_event":
            event = (first(value, "id") or first(value, "ID")) if isinstance(value, list) else value
            if isinstance(event, str):
                events.append("事件“" + (short_name(table, event + ".t") or event) + "”")
        elif key in ("add_modifier", "remove_modifier", "activate_law", "add_journal_entry",
                     "add_banned_goods", "remove_banned_goods"):
            if isinstance(value, list):
                value = first(value, "name") or first(value, "type")
            if isinstance(value, str):
                verb = {"add_modifier": "添加修正", "remove_modifier": "移除修正",
                        "activate_law": "实施", "add_journal_entry": "开启",
                        "add_banned_goods": "禁止", "remove_banned_goods": "解禁"}[key]
                changes.append(verb + (short_name(table, value.split(":")[-1]) or value))
        elif key in ("add_loyalists", "add_radicals", "change_relations", "change_variable", "set_state_owner"):
            changes.append({"add_loyalists": "增加效忠派", "add_radicals": "增加激进派",
                            "set_state_owner": "转移地区归属", "change_relations": "改变外交关系",
                            "change_variable": "调整变量"}[key])
        elif key and value == "yes":
            label = short_name(table, key + "_tt").removeprefix("…的").rstrip("…")
            if label and "…" not in label:
                changes.append(label)
    labels = list(dict.fromkeys(events + changes))
    if labels:
        while len(labels) > 1 and (len(labels) > 3 or len("、".join(labels)) > 60):
            labels.pop()
        return "可能涉及" + "、".join(labels)
    if any(k and k.endswith(("_cleanup", "_cleanup_effect")) for k, _, _ in effect):
        return "清理条目状态"
    return "更新脚本状态" if effect else "无直接效果记录"


def outcome(block, table, kind=None):
    flags = items(block, "flags")
    header = first(block, "header", "")
    kind = kind or outcome_kind(header, flags)
    trigger = [node for part in values(block, "trigger") for node in part]
    effect = rules([node for part in values(block, "effect") for node in part])
    other = rules([node for part in values(block, "effect_all_involved") for node in part])
    goal = goal_text(trigger, table) if trigger else "达到期限" if kind == "timeout" else "无触发条件记录"
    if goal == "按条目专属条件核验" and kind == "other":
        goal = short_name(table, header) or goal
    summary = effect_text(effect + other, table)
    item = dict(kind=kind, header=header, flags=flags, trigger=trigger, effect=effect,
                goal=goal[:64], summary=summary[:64])
    if values(block, "effect_all_involved"):
        item["effect_all_involved"] = other
    # Option previews describe possible event choices, not automatic effects.
    previews = [select(desc, {"header", "trigger", "effect"}) for desc in values(block, "event_outcome_effect_desc")]
    if previews:
        item["event_options"] = previews
    return item


def entry(block, key, table):
    record = select(block, ENTRY_FIELDS)
    record["name"] = title(block, key, table)
    for field in ("scripted_button", "scripted_progress_bar"):
        record[field] = items(block, field)
    # Keep each modifier paired with its scaling expression, including repeated blocks.
    for field in ("modifiers_while_active", "scaling_modifiers_while_active"):
        groups = values(block, field)
        if groups:
            record[field] = groups
    endings = [outcome(part, table) for part in values(block, "outcome")]
    for kind, (condition, effects) in LEGACY.items():
        parts = [("trigger" if name == condition else "effect", "=", value)
                 for name, _, value in block if name and (name == condition or name in effects)]
        if parts:
            endings.append(outcome(parts, table, kind))
    record["outcomes"] = endings
    return record


def button(block, key, table):
    record = select(block, BUTTON_FIELDS)
    record["name"] = title(block, key, table)
    if isinstance(first(block, "name"), list):
        record["aliases"] = [short_name(table, v) or v for k, _, v in walk(first(block, "name"))
                             if k == "desc" and isinstance(v, str)]
    record["summary"] = effect_text(record.get("effect", []), table)[:64]
    return record


def progress_bar(block, key, table):
    return dict(select(block, BAR_FIELDS), name=title(block, key, table))


def custom_button_names(common, table, buttons):
    """Resolve buttons whose entire display name is selected by a live GetCustom call."""
    names = {}
    for key, data in buttons.items():
        if data["name"] == key:
            match = re.search(r"GetCustom\('([\w.-]+)'\)", table.get(key, ""))
            if match:
                names[match[1]] = data
    if not names:
        return
    for path in sorted((common / "customizable_localization").rglob("*.txt")):
        source = path.read_text(encoding="utf-8-sig")
        if not any(name in source for name in names):
            continue
        for name, _, body in pdx.parse(source):
            if name in names:
                labels = [short_name(table, first(item, "localization_key")) for item in values(body, "text")]
                labels = [label for label in labels if label]
                if labels:
                    names[name].update(name=labels[0], aliases=labels)


def definitions(folder, convert, table):
    result = {}
    for path in sorted(folder.rglob("*.txt")):
        for key, op, block in pdx.parse(path.read_text(encoding="utf-8-sig")):
            if key and key.startswith("@"):
                continue
            if not key or key in result or op != "=" or not isinstance(block, list):
                raise ValueError(f"{path.name} 中有重复或无法解析的定义 {key!r}")
            result[key] = convert(block, key, table)
    if not result:
        raise ValueError(f"{folder} 未找到定义")
    return result


def extract_catalog(common, table):
    entries = definitions(common / "journal_entries", entry, table)
    buttons = definitions(common / "scripted_buttons", button, table)
    custom_button_names(common, table, buttons)
    bars = definitions(common / "scripted_progress_bars", progress_bar, table)
    for field, index in (("scripted_button", buttons), ("scripted_progress_bar", bars)):
        missing = {ref for item in entries.values() for ref in item[field] if ref not in index}
        if missing:
            raise ValueError(f"缺少 {field} 定义 {sorted(missing)}")
    return dict(entries=entries, buttons=buttons, progress_bars=bars)


def encode(catalog):
    """Keep each definition on one line for small, reviewable data updates."""
    blocks = []
    for section, records in catalog.items():
        rows = [json.dumps(key) + ":" + json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                for key, item in sorted(records.items())]
        blocks.append(json.dumps(section) + ":{\n" + ",\n".join(rows) + "\n}")
    return "{\n" + ",\n".join(blocks) + "\n}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只读比较本机脚本与已有索引")
    args = parser.parse_args()
    catalog = extract_catalog(Path(paths.common_dir()), load_localization("simp_chinese"))
    text = encode(catalog)
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != text:
            parser.error("日志索引与当前游戏文件不同，请重新提取")
    else:
        OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    total = sum(len(item["outcomes"]) for item in catalog["entries"].values())
    print(f"条目 {len(catalog['entries'])}，结局 {total}，按钮 {len(catalog['buttons'])}，"
          f"进度条 {len(catalog['progress_bars'])}")


if __name__ == "__main__":
    main()
