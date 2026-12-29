"""Qing events and journal entries, based on the 1.15.3 event scripts."""
import re
from unicodedata import normalize

from agent.bridge import plain
from agent.strategy.config import Decision, profile
from agent.strategy.facts import amount, fragile_points


CONCEDE = ("我们不能得罪", "we cannot risk the ire of")
BOXER = "je_boxer_rebellion"
PAN = "pan-nationalism"


def radical_share(world):
    c = getattr(world, "country", {})
    total, radicals = c.get("population"), c.get("radicals")
    if amount(total) and amount(radicals) and 0 <= radicals <= total and total > 0:
        return radicals / total
    return None


def defer_pan_nationalism(world):
    """A national warning proxy, never proof of the Han-specific 10% trigger."""
    if (getattr(world, "country", {}).get("tag") != "CHI" or PAN in (getattr(world, "researched", None) or ())
            or getattr(world, "researching", None) == PAN or PAN in (getattr(world, "research_queue", ()) or ())
            or BOXER in (getattr(world, "journal_keys", None) or ())
            or any(e.get("key") == BOXER and e.get("active") is not False
                   for e in (getattr(world, "journal", None) or {}).get("journal_entries") or ())):
        return False
    share = radical_share(world)
    return share is not None and share >= .10


def _label(value):
    s = normalize("NFKC", plain(value or "")).replace("\x16", "")
    return " ".join(s.casefold().split()).rstrip(" !。.?")


def visible_choice(options, names, forbidden=()):
    """Bind an audited localized label to one enabled option, regardless of UI order."""
    labels = {_label(name) for name in names if name}
    matches = [o for o in options if o.get("enabled") is True and _label(o.get("text")) in labels]
    if len(matches) != 1:
        return None
    selected = matches[0]
    index = selected.get("option")
    if type(index) is not int or index < 0 or sum(o.get("option") == index for o in options) != 1:
        return None
    desc = _label(selected.get("desc"))
    if any(marker in desc for marker in (*forbidden, "宣战", "发动外交博弈", "declare war", "start a diplomatic play")):
        return None
    return index


def boxer_reply(world, key, options, unity):
    """1.15.3 events/boxer_rebellion_events and script_values/event_values.

    Both timeout options lose one point. Never infer a smaller price for a
    coup solely from the nationwide radical count or absent culture counts.
    """
    if key == "boxer_rebellion_events.1":
        choice = visible_choice(options, ("盲从愚妄，终亦泯然愚妄也。", "These fanatics would spell our doom."),
                                ("-100", "−100", "扶清灭洋"))
        why = ("不支持起事，相关国家关系 +20，汉文化人口激进化比例修正 +20%。"
               "支持会使关系 −100、增加汉族及部分宗教群体激进派，不能据此断言净损失更低")
    elif key == "boxer_rebellion_events.3":
        points = _unity(world, unity)
        if points is None or points <= 1:
            return None, "两种结局均扣一点统一，可能触发分裂，停止推进"
        choice = visible_choice(options, ("这些屈辱会结束吗？", "Will these humiliations ever end?"),
                                ("衍圣公", "主流文化", "紫禁城", "duke yansheng", "primary culture"))
        why = ("超时两项均扣一点统一。保留现政体，汉文化人口激进化比例修正 +20%。"
               "改朝还会移除满族主流文化、令满族激进化比例修正 +75%，并可能收紧公民权")
    elif key == "boxer_rebellion_events.2":
        # Both restore one point. Only use a verifiable national label or
        # the corresponding effect; the other Chinese label names the ruler.
        country = getattr(world, "name", "")
        names = (f"{country}万岁万万岁！", f"May {country} endure for ten thousand years!") if country else ()
        choice = visible_choice(options, names, ("尊王", "revere the emperor"))
        if choice is None:
            candidates = [o.get("text") for o in options if any(
                s in _label(o.get("desc")) for s in ("义和", "united in righteousness"))]
            choice = visible_choice(options, candidates)
        why = "选择国家团结，统一加一点，缓解政治运动造成的激进化"
        if choice is None:
            candidates = [o.get("text") for o in options if any(
                s in _label(o.get("desc")) for s in ("尊王", "revere the emperor"))]
            choice = visible_choice(options, candidates, ("united in righteousness",))
            why = "仅核实尊王效果，恢复一点统一并降低动乱影响"
    else:
        return None, "义和团事件类型无法核实"
    return (choice, why) if choice is not None else (None, "无法核实唯一安全的事件选项，不按默认或下标猜测")


def _unity(world, observed):
    """A concession costs one point. Do not infer a safety margin from the date."""
    country = getattr(world, "country", {})
    journal = getattr(world, "journal", {})
    readings = [v for v in (observed, country.get("fragile_unity"), fragile_points(journal)) if v is not None]
    if not readings or any(not amount(v) or not float(v).is_integer() or v != readings[0] for v in readings):
        return None
    return int(readings[0])


def opium_choices(world, policy, unity):
    """The old 'guarded' profile cannot authorize resistance on the basis of strength.

    opium_wars.1.a immediately sends opium_wars.2 to an eligible exporter.
    Delaying the journal button does not undo that branch.
    """
    points = _unity(world, unity)
    c = getattr(world, "country", {})
    if (points is None or points <= 1 or c.get("tag") not in (None, "CHI")
            or any(c.get(k) for k in ("opium_target", "opium_conceded", "lost_opium_wars"))):
        return ()
    return CONCEDE


def opium_reply(world, options, unity):
    """Only a unique, visible concession is safe. Never use the game's default."""
    phrases = opium_choices(world, profile(world), unity)
    matches = []
    for option in options:
        index = option.get("option")
        if option.get("enabled") is not True or type(index) is not int or index < 0:
            continue
        label = plain(option.get("text") or "").replace("\x16", "").strip().casefold()
        # The exporter's name varies and may contain country-icon markers.
        if any(re.fullmatch(re.escape(prefix) + r"\s*\w[^。！？；;!\n]*[。.]?", label) for prefix in phrases):
            matches.append(index)
    if len(matches) != 1 or sum(o.get("option") == matches[0] for o in options) != 1:
        return None
    return matches[0]


def opium_reason(world, chosen):
    points = _unity(world, None)
    if chosen is None:
        if points is None or points <= 1:
            return "鸦片危机，统一点数不足或无法核实，停止推进以防分裂"
        return "鸦片危机，未核实唯一安全的让步选项，停止推进"
    return ("鸦片危机，选择让步以优先发展经济并避免触发出口国的战争事件，"
            "统一减 1、激进派增加，鸦片瘾修正持续 7300 天，生活水平减 1、攻防各降 50%")


def journal(world):
    policy = profile(world)
    # Old saves can already be on the resistance branch. A new ban raises
    # aggression against Qing (+100 in 00_default_strategy.txt). Do not
    # escalate on resume, and never reverse an existing ban automatically.
    if policy.get("opium_war") != "continue_resistance" or not world.country.get("opium_target"):
        return
    for entry in world.journal.get("journal_entries", ()):
        if entry["key"] != "je_opium_obsession" or entry.get("active") is False:
            continue
        for button in entry.get("buttons", ()):
            if (button.get("possible") is True and not button.get("selected") and not button.get("cooldown")
                    and button["name"] in policy.get("opium", {}).get("ban_buttons", ())):
                yield Decision("journal", dict(entry=entry["key"], button=button["name"]),
                               "已接下禁烟日志，和平禁贸月份才会累计")
                return
