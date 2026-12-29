"""MCP 入口。策略全部在代码里（strategy/），这里只暴露薄工具：

- play / step / advise     自动玩若干个月 / 只走一个月的决策 / 只看计划不执行
- get_state / act / query  实时局面、手动下发一个动作、求任意界面表达式
- launch_game / health     启动游戏（不经启动器、注入桥接层）/ 桥接层是否在线
- search / lookup / rank_buildings / building_economics   查游戏定义、算建筑经济账
- country_state / save_summary                             解析存档（兜底，慢）

运行：python -m agent.server（工作目录 src/），或见仓库根目录的 .mcp.json。
"""

from __future__ import annotations

import inspect
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal, get_type_hints
from pydantic import TypeAdapter

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "agent"

from mcp.server.mcpserver import MCPServer  # noqa: E402

from agent import gamedata, observe, paths, pdx, save, state  # noqa: E402
from agent.actions import ActionResult  # noqa: E402
from agent.coverage import Coverage  # noqa: E402
from agent.bridge import Bridge, BridgeError, GameError, plain  # noqa: E402
from agent.game import Clock, Date, launch, running, wait_in_game  # noqa: E402
from agent.strategy import economy  # noqa: E402
from agent.session import SessionService  # noqa: E402

bridge = Bridge()
sessions = SessionService(bridge)

# act 里参数放在 params 的动作：Actions 方法名 → 参数说明
ACT_PARAMS = {
    "command": "cmd, probe, path=[[列表, 下标]...], target, probe_path",
    "set_wage": "which: Government/Military, level",
    "set_supply_ships": "level",
    "set_trade_policy": "goods, side: Import/Export, policy: TariffsNone/TariffsLow/TariffsHigh/TariffsMax/"
                        "SubventionsLow/SubventionsHigh/SubventionsMax",
    "toggle_consumption_tax": "goods",
    "country_command": "cmd: MobilizeAllArmies/DemobilizeAllArmies/PauseConstruction/ResumeConstruction/"
                       "PauseShipConstruction/ResumeShipConstruction/DeclareBankruptcy/LeavePowerBloc",
    "company": "key: 公司类型, create: true 创建 / false 解散",
    "negotiate": "ig_index: 利益集团下标",
    "choose_event_option": "event_id, option（events 工具列出的序号）",
    "press_button": "entry: 日志条目 key, button: 按钮名字, instance_id: 多实例时须提供 journal 工具列出的编号",
    "take_decision": "decision: 决议名字（journal 工具列出）",
    "set_institution": "institution: 机构名字, level",
    "stop_institution_change": "institution",
    "toggle_movement": "movement: 运动名字, action: Bolstering/Suppression",
    "stop_enacting": "（无参数）取消正在推行的法律",
    "impose_law": "subject: 附属国名字, law: 法律名字",
    "repeal_amendment": "amendment: 修正案名字",
    "move_construction": "index（construction_queue 里的序号）, how: Up/Down/ToTop/ToBottom, private=false",
    "cancel_construction": "index, private=false",
    "building_action": "state: 州 id 或州名, building: building_* 键, cmd: ToggleSubsidies/ToggleSubsidiesOn/"
                       "ToggleSubsidiesOff/ToggleAutoExpand(On/Off)/TogglePrivatization/Nationalize(levels)/Downsize/"
                       "CancelConstruction/PauseConstructionOutput/ResumeConstructionOutput/"
                       "ResetProductionMethodsToStandard/GetBuildingType.ResetProductionMethodsToStandard",
    "construction_speed": "pm: 建造部门生产方式（全部换成它），或 pause: true/false（暂停 / 恢复全部建造）",
    "set_decree": "state, decree: 法令中文名",
    "remove_decree": "state, decree",
    "state_action": "state, cmd: IncorporateState/UnincorporateState/TogglePauseColonization/AbandonColony",
    "colonize": "region: STATE_* 键",
    "toggle_charter": "company: 公司类型 key, charter: 特许状中文名（如 贸易权）",
    "target_charter": "company, charter: industry_charter/monopoly_charter/colonization_charter, "
                      "building: building_* 或 region: STATE_*（再执行一次是撤销）",
    "queue_research": "tech, how: ResearchWithUnlocks/AddToQueueWithUnlocks/RemoveFromQueue",
    "diplomatic_action": "country: tag 或 STATE_* 地区键, action: 外交行动 key（diplomacy 工具列出）",
    "start_play": "play: 博弈类型 key（dp_humiliation…）, country: tag 或 state: STATE_*",
    "play_stance": "play: plays 里的序号, cmd: Yield/DeclareNeutrality/BeOnTheFence/LeanTowardsInitiator/"
                   "LeanTowardsTarget/SupportInitiator/SupportTarget/SwitchSide",
    "war_goal": "goal, cmd: MakeWarGoalPrimaryDemand/ToggleIsPressedInPotentialPeaceDeal, play=博弈序号 或 war=战争序号, "
                "side=Initiator/Target（博弈）或 Attackers/Defenders（战争）",
    "peace": "war: 战争序号, how: ProposePeaceDeal/SetWhitePeace/Capitulate（投降不可逆）",
    "accept_peace": "war: 战争序号（对方提出的和约，接受开关）",
    "withdraw_treaty": "index（diplomacy 工具 treaties 的序号）",
    "recruit_commander": "index（人选序号）, admiral=false, formation=-1（编队序号，-1 不编入）, direct=false",
    "commander_action": "index（将领序号）, cmd: Promote/Unassign/Assign/Order, admiral=false, target（编队或命令序号）",
    "default_construction_fleet": "fleet（舰队序号，-1 清除）",
    "form_country": "formation: 可成立国家的中文名",
    "kick_from_bloc": "member: 成员国中文名（集团领袖）",
    "upgrade_principle": "index（集团原则序号）",
    "support_candidate": "formation, candidate（候选国序号）",
    "answer_proposal": "index（diplomacy 工具里 proposals 的序号）, accept: true/false",
    # 军事 / 舰船 / 覆盖层（Coverage）
    "formations": "fleets=false（陆军）/true（海军）",
    "formation_action": "index, cmd: Mobilize/Demobilize/RaiseConscripts/Disband/DisembarkFormation/"
                        "RecallForRepairs/RemoveNavalMission/RetrofitShips/RetrofitShipsAndStation/"
                        "CancelRetrofitShips/GetUpgradeAllUnitsCommand, fleets=false",
    "select_supply_priority": "index, priority: low/medium/high, fleets=false",
    "select_formation": "index, fleets=false（界面选择层，数据系统里可能无效）",
    "selected_action": "cmd: MobilizeSelectedArmies/...，可带 state_path/mission_path/order_path",
    "unit_entries": "index, fleets=false",
    "unit_entry_action": "index, entry, cmd: SetDefaultUnitType/DisbandRegular/DisbandConscript/"
                         "UpgradeRegular/UpgradeConscript, fleets=false",
    "unit_group_action": "index, group, cmd=UpgradeGroup",
    "combat_units": "index, entry, fleets=false",
    "combat_unit_action": "index, entry, unit, cmd=Disband",
    "mobilization_options": "index, fleets=false",
    "mobilization_action": "index, option, fleets=false",
    "naval_missions": "index（舰队序号）, fleets=true",
    "naval_mission_action": "index, mission, cmd=CreateNavalMission/CreateNavalMissionWithPreviousArea",
    "upgrade_all": "index, fleets=false",
    "panel_upgrade_all": "（无参数）逐个编队升级全部单位",
    "decommission_supply_ships": "count=1",
    "ships": "fleet=-1（全部）/编队序号, fleets=false",
    "ship_action": "index, cmd: AssignAsFlagship/UnassignAsFlagship/CancelRetrofit/Retrofit/Decommission/"
                   "SetNextFlagshipOrnament/SetPrevFlagshipOrnament/ToggleFlagshipSignalFlags/ChangeTemplate"
                   "（ChangeTemplate 需 template）, fleet=-1, fleets=false, template=-1",
    "templates": "（无参数）",
    "template_action": "index, cmd: QueueConstruction/CancelConstruction/DeleteTemplate/SetAsDefaultForCountry/"
                       "QueueConstructionForFleet/CancelConstructionForFleet/SetAsDefaultForFleet, fleet=-1",
    "ship_constructions": "（无参数）",
    "ship_construction_action": "index, cmd: Cancel/MoveUp/MoveDown/MoveToTop/MoveToBottom",
    "ship_construction_move": "index, to",
    "ship_selection": "（无参数）",
    "select_all_ships": "（无参数）",
    "ship_selection_action": "cmd: Retrofit/Decommission/ChangeTemplate（需 template）",
    "hq_action": "formation, cmd=GetStationSelectedFormationsCommand, fleets=false",
    "front_action": "war, cmd=GetDeploySelectedFormationsCommand",
    "invasions": "war",
    "invasion_action": "war, index, cmd: Cancel/DeployArmyToDefend/DeployFleetToDefend/"
                       "GetDeploySelectedFormationsCommand, formation=-1",
    "building_type_action": "key（building_*）, cmd=ToggleMonopoly",
    "building_type_toggle_all": "key, cmd: Subsidies/AutoExpand/Privatization/RemoveAllPrivatization",
    "queue_military_construction": "state, building, formation, unit_type（CombatUnitType key）, fleets=false",
    "scripted_gui": "name（ScriptedGui 名字）",
    "toggle_ignore_decision": "decision（决议名字）",
    "toggle_ignore_formation": "formation（可成立国家名字）",
    "borrow_settings": "index, fleets=false",
    "borrow_setting": "index, setting（borrow_settings 里的序号）, fleets=false",
    "rename_company": "key（公司类型 key）, new_name",
    "rename_formation": "index, new_name, fleets=false",
    "rename_ship": "index, new_name, fleet=-1, fleets=false",
    "rename_state": "state（州 id 或州名）, new_name",
    "rename_prestige_good": "company（公司类型 key）, index, new_name",
    "add_war_goal": "play（plays 序号）, type_index（可选目标类型序号）, goal_index（该类型的第几个目标）",
    "create_sway": "play, country（tag）, type_index=-1, offer=-1",
    "transfer_formation": "left（编队序号）, right=-1, fleets=false",
    "power_bloc_formation": "（无参数）",
    "ship_designer_create": "edit=false（false 新建 / true 编辑）, template=-1",
    "randomize_ruler": "（无参数）刷新君主候选人",
    "set_ruler": "offer（候选人序号）",
    "embark_formation": "army（陆军序号）, fleet（舰队序号）, fleets=true",
    "strait_action": "kind: toll/access/allowed, value: NoTolls/LowTolls/MediumTolls/HighTolls、"
                     "Open/NoMilitary/Closed、OnlyController/OnlyAllies/NoEnemies, index=-1",
}

server = MCPServer(
    name="victoria3",
    instructions=(
        "《维多利亚 3》单机辅助：读取局面、预览策略、执行玩家动作或自动游玩。\n"
        "用 get_state 读取局面，advise 预览完整计划和预算，step 执行一次，play 推进多月。\n"
        "act 或领域工具可手动操作。play/step 共享持久会话与游戏日期冷却；同日重复 step 返回已完成结果。\n"
        "已知读档或手动恢复后可用 reset_session 清除旧控制记忆。结果未知时先核验游戏，勿盲目重试。\n"
        "id 一律是游戏内部 id（building_food_industry、pm_bakery、grain）；不知道 id 先用 search。\n"
        "仅用于单机游玩，不得用于多人模式。"
    ),
)


def _econ_dict(gd: gamedata.GameData, e: economy.BuildingEconomics) -> dict[str, Any]:
    return {
        "building": e.building,
        "name": gd.name("buildings", e.building),
        "construction": e.construction,
        "value_added": round(e.value_added, 1),
        "per_construction": round(e.per_construction, 3) if e.per_construction else None,
        "workers": e.workers,
        "per_worker": round(e.per_worker, 4) if e.per_worker else None,
        "inputs": e.inputs,
        "outputs": e.outputs,
        "pms": [{"pmg": c.pmg, "pm": c.pm, "name": gd.name("production_methods", c.pm),
                 "value_added": round(c.value_added, 1)} for c in e.choices],
    }


@server.tool(description="按 id 或中英文名模糊查找游戏定义（商品、建筑、生产方式、科技、法律）。")
def search(text: str, limit: int = 20) -> list[dict[str, str]]:
    return gamedata.get().search(text, limit)


@server.tool(description=(
    "读取一条游戏定义。kind 取 goods / buildings / production_methods / "
    "production_method_groups / technologies / laws / law_groups。"
))
def lookup(kind: str, id: str) -> dict[str, Any]:
    gd = gamedata.get()
    if kind not in gamedata.TABLES:
        return {"ok": False, "error": f"未知的 kind：{kind}", "kinds": list(gamedata.TABLES)}
    row = gd.table(kind).get(id)
    if row is None:
        return {"ok": False, "error": f"{kind} 里没有 {id}", "similar": gd.search(id, 5)}
    return {"ok": True, "kind": kind, "id": id, **row}


@server.tool(description=(
    "可建造建筑按「每点建造力的每周增加值」排序（产出 − 投入，按商品价格；不含工资）。"
    "from_save=true 时用最新存档里玩家国家的本地价格、已研究科技、现行法律（解析约 15 秒，之后缓存）。"
    "否则：techs 给定时只看已解锁的（自动补前置）；laws 给定时按法律过滤生产方式。"
    "prices 覆盖商品价格（默认基准价）。尚未检查各州是否有对应资源。"
))
def rank_buildings(from_save: bool = False, techs: list[str] | None = None,
                   laws: list[str] | None = None, prices: dict[str, float] | None = None,
                   limit: int = 20) -> list[dict[str, Any]] | dict[str, Any]:
    gd = gamedata.get()
    if from_save:
        cs = _player_state()
        if isinstance(cs, dict):
            return cs
        tech_set, law_set = cs.techs, cs.laws
        merged = {**gd.base_prices(), **cs.prices, **(prices or {})}
    else:
        tech_set = gd.tech_closure(set(techs)) if techs is not None else None
        law_set = set(laws) if laws is not None else None
        merged = {**gd.base_prices(), **(prices or {})}
    return [_econ_dict(gd, e) for e in economy.rank_buildings(gd, merged, tech_set, law_set, limit)]


@server.tool(description="单个建筑的经济账：逐个生产方式组挑增加值最高的已解锁生产方式。参数同 rank_buildings。")
def building_economics(building: str, techs: list[str] | None = None, laws: list[str] | None = None,
                       prices: dict[str, float] | None = None) -> dict[str, Any]:
    gd = gamedata.get()
    if building not in gd.buildings:
        return {"ok": False, "error": f"没有建筑 {building}", "similar": gd.search(building, 5)}
    tech_set = gd.tech_closure(set(techs)) if techs is not None else None
    law_set = set(laws) if laws is not None else None
    merged = {**gd.base_prices(), **(prices or {})}
    return {"ok": True, **_econ_dict(gd, economy.building_economics(gd, building, merged, tech_set, law_set))}


@server.tool(description=(
    "读存档并列出顶层结构（每个键的类型与大小）。path 为空时读存档目录里最新的 .v3。"
    "只支持文本存档：用 -debug_mode 启动游戏后保存的存档。大存档可能要一分钟以上。"
))
def save_summary(path: str = "") -> dict[str, Any]:
    path = path or paths.latest_save() or ""
    if not path:
        return {"ok": False, "error": f"存档目录里没有 .v3：{paths.save_dir()}"}
    try:
        raw = save.read_raw(path)
        state = pdx.to_obj(pdx.parse(raw.gamestate))
    except (OSError, save.SaveFormatError, pdx.ParseError) as e:
        return {"ok": False, "path": path, "error": str(e)}
    if not isinstance(state, dict):
        return {"ok": False, "path": path, "error": "gamestate 顶层不是键值块"}
    keys = {k: _shape(v) for k, v in state.items()}
    return {"ok": True, "path": path, "header": raw.header, "date": state.get("date"), "keys": keys}


def _player_state(path: str = "") -> state.CountryState | dict[str, Any]:
    path = path or paths.latest_save() or ""
    if not path:
        return {"ok": False, "error": f"存档目录里没有 .v3：{paths.save_dir()}"}
    try:
        return state.extract(state.load_gamestate(path), gamedata.get())
    except (OSError, save.SaveFormatError, pdx.ParseError, KeyError, ValueError) as e:
        return {"ok": False, "path": path, "error": f"{type(e).__name__}: {e}"}


@server.tool(description=(
    "玩家国家的当前局面（读最新或指定存档）：国库、收支、税率、本地与世界市场价格（与基准价对比）、"
    "已研究科技、现行法律，以及各州建筑（等级、生产方式、雇佣、利润）。"
    "解析约 15 秒，存档未变时走缓存。"
))
def country_state(path: str = "", states_limit: int = 12) -> dict[str, Any]:
    cs = _player_state(path)
    if isinstance(cs, dict):
        return cs
    gd = gamedata.get()
    base = gd.base_prices()
    prices = {g: {"name": gd.name("goods", g), "local": round(p, 2),
                  "world": round(cs.world_prices[g], 2) if g in cs.world_prices else None,
                  "base": base.get(g)}
              for g, p in sorted(cs.prices.items())}
    states_out = []
    for s in sorted(cs.states, key=lambda s: -sum(b.levels for b in s.buildings))[:states_limit]:
        states_out.append({
            "id": s.id, "region": s.region, "arable_land": s.arable_land,
            "infrastructure": s.infrastructure, "infrastructure_usage": s.infrastructure_usage,
            "buildings": [{"building": b.building, "name": gd.name("buildings", b.building),
                           "levels": b.levels, "pms": b.pms, "staffing": b.staffing,
                           "profit": round(b.profit, 1) if b.profit is not None else None}
                          for b in sorted(s.buildings, key=lambda b: -b.levels)],
        })
    return {
        "ok": True, "date": cs.date, "country_id": cs.country_id, "tag": cs.tag, "name": cs.name,
        "government": cs.government, "tax_level": cs.tax_level,
        "money": cs.money, "credit": cs.credit,
        "weekly_income": round(cs.weekly_income, 1), "weekly_expense": round(cs.weekly_expense, 1),
        "base_wage": cs.base_wage,
        "techs": sorted(cs.techs),
        "laws": [{"law": law, "name": gd.name("laws", law),
                  "group": (gd.laws.get(law) or {}).get("group")} for law in sorted(cs.laws)],
        "prices": prices,
        "states": states_out,
    }


# ------------------------------------------------------------------ 游玩（经桥接层）

@server.tool(description=(
    "按策略自动玩 months 个月（每月：读局面 → 决策 → 执行并逐条核实 → 推进到下月 1 日）。"
    "save 不为空时先重启游戏并载入该存档；tag 不为空时用控制台换成该国（如 PRU）。"
    "baseline=true 时不做任何动作，只记录指标（对照组）。结果追加到 logs/runs.jsonl。"
))
def play(months: int = 12, save: str = "", tag: str = "", baseline: bool = False,
         label: str = "") -> dict[str, Any]:
    if not isinstance(months, int) or isinstance(months, bool) or not 1 <= months <= 1200:
        raise ValueError("months 必须是 1–1200 的整数")
    with sessions.write():
        if save:
            sessions.reset()
            launch(save=save, restart=True, autosave="yearly")
        wait_in_game(bridge)
        if tag:
            sessions.reset()
            Clock(bridge).pause()
            bridge.console(f"tag {tag}")
        label = label or ("baseline" if baseline else "strategy") + (f":{tag}" if tag else "")
        s = sessions.play(months, label=label, act=not baseline)
        s.pop("history", None)
        return s


@server.tool(description="按策略走一个月的决策并执行（不推进时间），返回做了什么、为什么。")
def step() -> dict[str, Any]:
    return sessions.step()


@server.tool(description="策略本月会怎么做、为什么（不执行）。")
def advise() -> dict[str, Any]:
    snap, plan = sessions.advise()
    reforms = [dict(law=o.key, valid=o.valid, reason=o.why_not, success=o.success,
                    advance=o.advance, stall=o.stall, stance=dict(o.stance)) for o in snap.options]
    return {"date": str(snap.date), "country": snap.name, "plan": plan.summary(),
            "execution_plan": plan.to_dict(), "construction": plan.construction(),
            "journal_review": plan.ledger.get("journal", {}),
            "reforms": reforms, "commitments": observe.plain_data(snap.commitments),
            "derived_targets": {"bureaucracy_target": plan.facts.bureaucracy_target} if plan.facts else {},
            "scope": "与 step 共用完整计划。事件后重算，执行前复核状态变化。"}


@server.tool(description=(
    "清除自动控制会话（不改游戏）。用于已知读档、换战役或人工核验未完成操作后的恢复。"
    "会清除冷却和同日去重；结果未知时应先检查游戏实际状态。"
))
def reset_session() -> dict[str, Any]:
    return sessions.reset()


@server.tool(description=(
    "实时局面（经桥接层，约 1.5 秒）：日期、国库与收支、GDP、建造力、税级、法律、市场价格，"
    "以及各州（人口、基础设施、可招劳动力）与建筑（等级、雇佣、利润率、能否扩建）。states_limit 控制输出几个州。"
))
def get_state(states_limit: int = 8, buildings: bool = True) -> dict[str, Any]:
    snap = observe.snapshot(bridge, with_buildings=buildings)
    states_out = []
    for s in sorted(snap.states, key=lambda s: -(s.population or 0))[:states_limit]:
        states_out.append({
            "id": s.id, "name": s.name, "population": s.population, "labor": s.labor,
            "incorporated": s.incorporated, "infrastructure": s.infrastructure,
            "urbanization": s.urbanization, "has_urban_center": s.has_urban_center, "turmoil": s.turmoil,
            "urbanization_per_level": s.urbanization_per_level,
            "famine": s.famine, "isolated": s.isolated, "taxation_revenue": s.taxation_revenue,
            "tax_capacity": s.tax_capacity, "tax_capacity_usage": s.tax_capacity_usage,
            "tax_capacity_mult": s.tax_capacity_mult, "tax_waste_amount": s.tax_waste_amount,
            "uncollected_tax_amount": s.uncollected_tax_amount,
            "infrastructure_usage": s.infrastructure_usage, "free_arable": s.free_arable,
            "buildings": [{"building": k, "levels": r.levels, "queued": r.queued, "employment": r.employment,
                           "profitability": r.profitability, "can_queue": r.can_queue}
                          for k, r in s.buildings.items() if r.levels or r.queued]})
    return {"date": str(snap.date), "country": snap.name, **snap.country, **observe.rankings(bridge),
            "tax_level": snap.tax_level,
            "institution_details": ({name: vars(row) for name, row in snap.institution_details.items()}
                                    if snap.institution_details is not None else None),
            "researching": snap.researching, "laws": {g: l.key or l.name for g, l in snap.laws.items()},
            "prices": snap.prices, "states": states_out,
            "interest_groups": [vars(ig) for ig in snap.igs]}


@server.tool(description="单个玩家动作。常用参数可直接传入或放在 params。通过 action_schema 查询扩展动作。")
@sessions.mutation
def act(kind: str, level: str = "", tech: str = "", law: str = "", state: int = 0, building: str = "",
        pm: str = "", government: str = "", params: dict[str, Any] | None = None) -> dict[str, Any]:
    return manual(kind, params, level=level, tech=tech, law=law, state=state, building=building,
                  pm=pm, government=government)


CORE = {"set_tax": ("level",), "research": ("tech",), "enact_law": ("law",),
        "build": ("state", "building"), "set_pm": ("state", "building", "pm"),
        "reform_government": ("government",)}


@server.tool(description="列出可用动作，或查询某一动作的参数。")
def action_schema(kind: str = "") -> dict[str, Any]:
    if not kind:
        return {"kinds": sorted(set(CORE) | set(ACT_PARAMS))}
    if kind in CORE:
        return {"kind": kind, "required": list(CORE[kind])}
    if kind in ACT_PARAMS:
        method = getattr(Coverage(bridge), kind)
        return {"kind": kind, "description": ACT_PARAMS[kind],
                "parameters": {k: {"type": str(v.annotation), "required": v.default is inspect.Parameter.empty}
                               for k, v in inspect.signature(method).parameters.items()}}
    return ActionResult(False, kind, "未知动作", status="blocked").to_dict()


def manual(kind, params=None, **direct):
    a = Coverage(bridge)
    args = dict(params or {})
    try:
        if kind in ACT_PARAMS:
            method = getattr(a, kind)
            bound = inspect.signature(method).bind(**args)
            hints = get_type_hints(method)
            for k, value in bound.arguments.items():
                if k in hints:
                    args[k] = TypeAdapter(hints[k]).validate_python(value, strict=True)
            result = method(**args)
        elif kind in CORE:
            names = CORE[kind]
            if args.keys() - set(names):
                raise ValueError("存在未知参数")
            for k in names:
                value = args.setdefault(k, direct.get(k))
                if k == "state":
                    if type(value) is not int or value <= 0:
                        raise ValueError("需要有效州 ID")
                elif not isinstance(value, str) or not value.strip():
                    raise ValueError(f"缺少 {k}")
            if kind == "reform_government":
                igs = {ig.name: ig.index for ig in observe.interest_groups(bridge)}
                members = [s.strip() for s in args["government"].replace("，", ",").split(",")]
                if len(set(members)) != len(members) or any(n not in igs for n in members):
                    raise ValueError("集团名称重复或不存在")
                result = a.reform_government([igs[n] for n in members])
            else:
                from agent.executor import dispatch
                from agent.strategy.config import Decision
                snap = observe.snapshot(bridge) if kind in ("enact_law", "build", "set_pm") else None
                result = dispatch(a, Decision(kind, args), snap)
        else:
            raise ValueError("未知动作")
    except (ValueError, TypeError) as exc:
        result = ActionResult(False, kind, str(exc), status="blocked")
    except (BridgeError, GameError) as exc:
        result = ActionResult(False, kind, str(exc), status="unknown")
    if not isinstance(result, ActionResult):
        result = ActionResult(True, kind, "查询结果", after=result, status="noop")
    return result.to_dict()


@server.tool(description="调整税级。")
@sessions.mutation
def set_tax(level: Literal["VeryLow", "Low", "Medium", "High", "VeryHigh"]) -> dict[str, Any]:
    return manual("set_tax", level=level)


@server.tool(description="在指定州排入一级建筑。")
@sessions.mutation
def build(state: int, building: str) -> dict[str, Any]:
    return manual("build", state=state, building=building)


@server.tool(description="开始推行一条法律。")
@sessions.mutation
def enact_law(law: str) -> dict[str, Any]:
    return manual("enact_law", law=law)


@server.tool(description="开始一项研究。")
@sessions.mutation
def research(tech: str) -> dict[str, Any]:
    return manual("research", tech=tech)


@server.tool(description="进行中的日志条目与其按钮、可见的决议；用 act(kind=press_button / take_decision) 执行。")
def journal() -> dict[str, Any]:
    try:
        return Coverage(bridge).journal()
    except (GameError, BridgeError) as e:
        return {"ok": False, "error": str(e)}


@server.tool(description="将领（admirals=true 为海军）、可招募人选（offers=true）与编队；用 act(kind=recruit_commander / commander_action) 操作。")
def military(admirals: bool = False, offers: bool = False) -> dict[str, Any]:
    a = Coverage(bridge)
    try:
        data = {"commanders": a.commanders(admirals, offers), "formations": a.formations(admirals)}
        if not admirals:
            data["units"] = observe.army_entries(bridge)
        return data
    except (GameError, BridgeError) as e:
        return {"ok": False, "error": str(e)}


@server.tool(description="政府（private=true 为私人）建造队列，按队列顺序；用 act(kind=move_construction / cancel_construction) 调整。")
def construction_queue(private: bool = False) -> list[dict[str, Any]] | dict[str, Any]:
    try:
        return Coverage(bridge).construction_queue(private)
    except (GameError, BridgeError) as e:
        return {"ok": False, "error": str(e)}


@server.tool(description=(
    "外交：country 给定时列出对该国（tag 或 STATE_* 地区键）可用 / 可能的外交行动及原因；"
    "另外总是返回玩家参与的外交博弈（plays）、研究队列和待回复的提议（proposals）。"
))
def diplomacy(country: str = "") -> dict[str, Any]:
    a = Coverage(bridge)
    try:
        out: dict[str, Any] = {"plays": a.plays(), "wars": a.wars(), "proposals": a.proposals(),
                               "treaties": a.treaties(), "research_queue": a.research_queue()}
        out["invasions"] = [dict(i, war=w["name"]) for w in out["wars"] for i in a.invasions(w["index"])]
        if country:
            out["actions"] = a.diplomatic_actions(country)
            out["treaty_ports"] = a.treaty_ports(country)
            out["investment_rights"] = a.investment_rights()
            out["embassy_count"] = a.embassy_count(bridge.read("[GetMetaPlayer.GetPlayedOrObservedCountry.GetTagName]"))
            out["opium_exposure"] = observe.opium_exposure(bridge)
        return out
    except (GameError, BridgeError, ValueError) as e:
        return {"ok": False, "error": str(e)}


@server.tool(description="玩家待处理的事件（含弹窗事件）与可选项；用 act(kind=choose_event_option) 选择。")
def events() -> list[dict[str, Any]] | dict[str, Any]:
    try:
        return Coverage(bridge).events()
    except (GameError, BridgeError) as e:
        return {"ok": False, "error": str(e)}


@server.tool(description=(
    "求一段界面表达式文本，如 \"[GetMetaPlayer.GetPlayedOrObservedCountry.GetGDP|2]\"。"
    "可用的函数见游戏控制台 dump_data_types 的输出（logs/data_types/）。"
))
def query(text: str) -> dict[str, Any]:
    try:
        raw = bridge.read(text)
        return {"ok": True, "raw": raw, "text": plain(raw)}
    except (GameError, BridgeError) as e:
        return {"ok": False, "error": str(e)}


@server.tool(description="启动游戏（不经启动器，-debug_mode）并注入桥接层；save 为空时继续最近的存档。restart=true 先关掉正在运行的游戏。")
def launch_game(save: str = "", restart: bool = False) -> dict[str, Any]:
    with sessions.write():
        if save and not restart and running():
            return {"ok": False, "error": "游戏已运行，当前战役未被替换或误作指定存档"}
        if restart or not running():
            sessions.reset()
        out = launch(save=save, restart=restart, autosave="yearly")
        wait_in_game(bridge)
        if save:
            Clock(bridge).pause()
        return {"ok": True, "output": out.strip()[-400:]}


@server.tool(description=(
    "按本机游戏版本直接新开 1836 单机战役（默认 CHI 大清），核对国家、日期后停在开局。"
    "不载入旧存档。已有游戏时默认拒绝替换，restart=true 将结束原进程，未保存的进度会丢失。"
))
def new_game(tag: str = "CHI", restart: bool = False) -> dict[str, Any]:
    tag = tag.upper()
    if not re.fullmatch(r"[A-Z0-9]{3}", tag):
        raise ValueError("需要三位国家代码，如 CHI")
    with sessions.write():
        gamedata.validate_installed_version()
        if running() and not restart:
            return {"ok": False, "error": "游戏已运行，当前战役未被替换"}
        launch(new_tag=tag, restart=restart, autosave="yearly")
        sessions.reset()
        wait_in_game(bridge, timeout=120)
        Clock(bridge).pause()
        name, country, tax, tech, date = observe.country(bridge)
        result = {"tag": country.get("tag"), "country": name, "date": str(date),
                  "version": gamedata.get().version, "tax_level": tax, "researching": tech}
        if country.get("tag") != tag or date != Date(1836, 1, 1):
            return {**result, "ok": False, "error": "新局国家或日期与请求不符，已暂停"}
        return {**result, "ok": True}


@server.tool(description=(
    "保留已写完的自动存档为独立的 v3mcp_<label>.v3，核对日期、国家和当前游戏版本，不覆盖已有文件。"
    "默认复制 autosave，需提供游戏日期（如 1841.1.1）和国家显示名。不会推进时间或触发立即存档。"
))
def checkpoint(label: str, date: str, country: str = "大清",
               source: Literal["autosave", "autosave_exit"] = "autosave") -> dict[str, Any]:
    with sessions.write():
        gamedata.validate_installed_version()
        return save.archive_autosave(Path(paths.save_dir()), label, date=str(Date.parse(date)),
                                     country=country, version=gamedata.get().version, source=source)


@server.tool(description="桥接层是否在线，以及定位到的游戏函数。")
def health() -> dict[str, Any]:
    try:
        return bridge.health()
    except BridgeError as e:
        return {"ok": False, "error": str(e)}


def _shape(v: Any) -> str:
    if isinstance(v, dict):
        return f"block({len(v)})"
    if isinstance(v, list):
        return f"list({len(v)})"
    return repr(v)[:40]


if __name__ == "__main__":
    server.run()
