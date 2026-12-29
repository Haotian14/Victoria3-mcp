# 大清 1836 交接

## 百年复盘后的离线优化

本轮停在离线核验阶段，未启动、续跑或重开游戏。[上一局完整复盘](qing-peace-1936.md)对应的是旧策略，原始战役标签为 `qing-peace`。该局停在 1936.1.1，终局存档 `v3mcp_qing-peace_1936.v3` 需保留。本轮结果见[离线验证说明](qing-capacity-offline.md)。

下次用户要求实测时，先用 `python scripts/campaign.py status` 确认当前状态。如果没有游戏在运行且标签尚未使用，执行 `python scripts/campaign.py new --label qing-capacity`，从 1.15.3 大清原生 1836 开局。不要以旧模板或分支替代复测。按 60、120、240 个月以及终局分别对照 `qing-peace`，同时比较实际利用率、私人投资池、国库、民生和领土。记录中途回退及未确认回执。

尤其核对私人建造队列的激活标记与点数之和、钢框升级后的实际新增吞吐和材料、将领候选及编队归属、战时目标变更、政党归属和教育提升的实际费用。只通过项目 MCP 观测，由自动程序下达所有游戏指令。

## 2026 年 12 月 27 日更新

自动战役入口已实现。先读 [战役运行说明](campaign.md) 和 [同版本实测记录](campaign-validation.md)，用 `python scripts/campaign.py status` 核对当前进程和日期。不要根据下面的旧暂停点直接重启游戏。

- 战役进程独立于聊天。默认新局用 `python scripts/campaign.py new`，续玩用 `python scripts/campaign.py resume`，主动停止用 `python scripts/campaign.py stop`，准备关游戏时用 `python scripts/campaign.py stop --at-save`。
- 游戏控制走已注册的项目 MCP 工具本地处理函数；策略不使用模型或外部服务。游戏进行中只读取落盘的进度与审计记录。所有写入只由单一自动游玩进程发出，避免手动决策替策略过关。
- 旧版对照、qing-v2、qing-v3、qing-v4 和后续分支的存档均应保留。复现原来十年档的建造力问题可对比 `python scripts/campaign_report.py --from-year 1841 --months 60 --construction qing-v3 qing-growth`。旧版在 1846 年有 137.97 点，新分支 226 点。五年内两者实际都满负荷。
- 日志管理覆盖活动实例与动态新增条目。入口为 `python scripts/campaign.py journal` 和 `python tools/audit_journal.py --campaign qing-journal`。旧局的士大夫反罢工法请愿已用 1851.1.1 原存档重现，新策略于 1851.10.1 核对生效，1851.11.1 核对结案。原始期限为 1853.7.27。
- 运行情况以 `logs/campaigns/<名称>/status.json`、`months.jsonl` 和相应存档哈希为准。历史分支有开发中断时，单列中断、恢复和人工游戏操作次数。不把条目消失、立法发起、选项已提交或名义白和直接当成目标已完成。

## 以下为上一轮交接存档

保留旧版对照的来源和当时的工作区说明。其启动命令、当前暂停位置和未完成事项可能已变更。

## 给新会话的提示词

> 继续 Victoria3-mcp，先读 `docs/next-session.md` 和工作区改动。最终目标是把全部游玩策略写进本地代码，让我只运行一条命令，程序就能从 1836 年大清新局或已有存档自主玩到战役结束或我主动停止。运行时不依赖 Codex 会话、大模型 API 或人工逐月决策。所有游戏交互只用项目 MCP，不使用计算机视觉、截图或模拟键鼠。
>
> 先检查现有策略、执行器和会话管理，复用已有代码，补齐一键启动、持续运行、暂停续玩和异常恢复。开发时可以让子代理研究攻略。将经验转成根据实时局势触发的规则、配置和回归测试。让程序自行处理建设、财政、科研、改革、外交、战争和事件，执行后核验结果。遇到失败要定位原因、修改代码、重新验证，避免用聊天里的临时指令替程序过关。
>
> 保护已归档的 1841 年对照局及备份。从 1.15.3 原生大清开局，先用同一入口无人干预运行五年，与旧策略对照。再逐步延长实测，验证长期表现和中断续玩。兼顾人均 GDP、生活水平、激进派、行政、创新、改革和实际施工，守住财政与统一。保留可继续玩的独立存档。用中文提供最终启动命令、停止和恢复方式、实测时长与尚未解决的问题。

## 程序自主游玩的验收标准

目前 `src/agent/strategy/` 和 `src/agent/data/strategy.json` 已承担策略决策，`runner.py` 按月决策、按周监控，`executor.py` 核验动作，`session.py` 维护会话。现有 `scripts/play.py` 和 MCP `play` 都按指定月数运行，默认 12 个月，单次上限 1200 个月。MCP 的 `new_game` 和 `checkpoint` 是独立工具。完整的一键流程尚待实现和验证。

- **一次启动。** 本地程序独立运行，由代码串联项目 MCP 的开局或读档、决策、执行、核验和推进。关闭聊天后仍能继续。显式区分新局与续玩，保护未保存的战役。
- **自主应变。** 通用策略根据财政、市场、人口、法律、战争和事件变化调整，大清特例放入国家配置或独立规则。将每次实测发现的问题转成可复现的测试，避免按固定日期照抄建造清单。
- **可停止、可恢复。** 区分主动停止、正常结束、暂时断连和动作结果未知。对可恢复错误做有限重试，写操作先读回并核验。无法确认时安全暂停，记录原因和恢复位置。保留存档与策略记忆，避免重复执行同月动作。
- **可验证。** 五年是首个对照点。记录连续无人干预运行的月数、异常与恢复次数、人工介入次数和主要国情指标。若某一步仍需模型临时决策，明确列为待补的代码能力。最终给出从启动到结束的实测证据。

## 当前边界

- 仅单机。游戏交互使用仓库 `.mcp.json` 注册的 `victoria3`。调用游戏本身会消耗内存，`play` 会推进时间并触发年度自动存档。无需桌面控制。
- 本机游戏和静态数据均为 1.15.3。旧模板 `v3mcp_start_1836.v3` 的文件头是 1.13.11。对比时使用原生新局。两次独立新局的随机事件可能不同。
- 工作区以 `0c5d998` 为基线。旧策略参考代码在本机 `logs/qing-reference-0c5d998/src/`，保留了启动适配，策略未改。工作区有未提交改动。开始试验前的所有本地存档和当时的会话记录已备份到 `logs/pre-qing-20261226/`。本机的 `logs/` 不随 Git 分发。
- **原生开局已经验证。新版策略还没有跑过五年。** 当前两组五年数据都属于旧策略，不能互相比出新版收益。`logs/qing-native-plan.json` 只是优化过程中的一次预览，新会话需重新执行 `advise`。

## 2026-12-26 暂停点

已在 1.15.3 原生大清跑完旧策略 60 个月。游戏保留在 **1841.1.1 暂停状态**，MCP 在归档前后均确认暂停。独立存档名为 `v3mcp_qing_control_1153_1841.v3`，位于用户的 Victoria 3 存档目录。副本与原件 SHA-256 相同，大小 109,095,732 字节。存档路径和校验值见 `logs/qing-native-old-checkpoint.json`。188 项离线测试已通过。

| 指标 | 1836.1.1 原生开局 | 1841.1.1 旧策略对照 |
|---|---:|---:|
| GDP | 86,285,695 | 95,119,413 |
| 人均 GDP | 0.23549 | 0.24872 |
| 国库 | 4,328,610 | 25,793,755 |
| 建造力 | 22 | 59，实际使用 59 |
| 生活水平 | 9.65 | 7.48 |
| 激进派 | 967 万 | 3,253 万 |
| 识字率 | 15.22% | 22.70% |
| 创新 | 50 | 57.86 |
| 行政力结余 | −115.95 | −439.15 |
| 脆弱的统一 | 5 | 4 |

这局周结余最终约 7.66 万。249 条财政记录没有观察到借款或违约。前后法律相同，发生了鸦片危机让步。重点是把财政余量转化为发展，同时缓解生活水平下降和行政缺口。对照数据取自 `logs/qing-native-old-60m.json`，首尾局面见 `logs/qing-native-opening.json` 和 `logs/qing-native-old-final.json`。另一个文件 `logs/qing-original-60m.json` 来自旧版本迁移档，不用于同版本主对照。

## 下一轮实测参考

下列 MCP 调用说明程序需要完成的步骤。开发时可单独诊断各工具。正式验收时由启动入口自动串联，分段记录也无需操作者逐段发指令。

1. 核对 `git status --short` 和 `git diff`，保留未跟踪的 `src/agent/strategy/materials.py` 和 `tests/test_qing.py`。运行 `python -X utf8 -m pytest tests -q`。确认没有另一个写入任务。通过 `health()`、`get_state(states_limit=0, buildings=false)`、`query(text="[TimeKeeper.IsPaused]")` 检查当前局。暂停返回 `1`。
2. 只有确认仍是本次已归档的对照局、没有其他战役或未保存进度，才调用 `new_game(tag="CHI", restart=true)`。游戏未运行时用 `new_game(tag="CHI")`。重启会结束原进程。不要在现有的 1841 对照局上继续推进来充当新策略试验。启动会重置控制记忆。
3. 核对 `ok=true`、`tag=CHI`、日期 `1836.1.1`、版本和暂停状态。对照开局国库约 432.9 万、GDP 约 8628.6 万、人口 3.664 亿、建造力 22、生活水平 9.65。记录新局实际值。这里没有生成首日磁盘档，独立副本要等游戏自身存盘。
4. 用 `advise()` 查看 `plan`、`reforms` 和 `construction.budget`，再用 `play(months=12, label="qing-v2-y1")`。看 `stopped`、`end`、`action_outcomes`，确认走满并暂停。若有执行结果未知，先读回状态，避免重发。按实际日期推进余下月份，合计 60 个月。不要传 `baseline=true`，它会关闭决策。
5. 在每个关键年份等年度自动存档写完，再调 `checkpoint(label="qing_v2_1841", date="1841.1.1")`，按实际存档日期与名称调整。该工具只复制已存在的自动存档，校验日期、国家与版本，同名会拒绝。核对副本与源文件哈希并保留原件。不同战役可能同名同日，记得核实自动存档的写入时间。
6. 返回值较大。将完整数据保存到 `logs/`，只打印必要指标。每轮的月度数据在 `logs/runs.jsonl`，周度财政记录在 `logs/fiscal.jsonl`。核对 `law_keys` 的变化，不用现行法律条数代替改革进度。分段多轮比较时取第一段开局、最后一段尾值和中间各段的风险指标。

若客户端没有挂载项目 MCP，可在仓库根目录用本地 Python 经 `agent.server.server.call_tool` 调用同一套工具。下面是只读示例。游戏工具需要当前机器上的桥接服务。

```powershell
$env:PYTHONPATH = "src"
@'
import asyncio, logging
from agent.server import server
logging.getLogger("httpx").setLevel(logging.WARNING)

async def main():
    reply = await server.call_tool("health", {})
    print(reply.structured_content)

asyncio.run(main())
'@ | python -X utf8 -
```

## 新策略要验证什么

- 先用短项目扩建造力。分别记录私人法定份额、实际施工和投资池，避免把暂借给私人的全部点数当作永久占用。候补项目按点数设上限。核对政府有没有闲置、原料是否长期缺货。
- 升级框架按整州和排队等级计入铁、工具等新增需求，同批决策共享材料预算。当前候选阈值为新增投入不超过卖单的 25%，预计买卖比不超过 1.40。新建一般投入容许到 1.55。这些是策略参数，效果需要实测。
- 先补全国行政缺口，避免仅因某个州有征税缺口就持续增建。初期尝试同州两级大学，观察雇佣和创新。改组时排除暂时负担不起的新机构，观察乡村民众入阁后合法性与实际通过概率。改革中的谷物供给风险按自给稻田和农田等级估算。
- 大清鸦片问题未解决时尝试提高进口关税。实际能否阻止事件仍未知。若危机发生，默认选择避免对英战争的选项，代价包括激进派与统一度损失。验证事件选择、生活水平、激进派占比和脆弱的统一，不以国库余额单独评判。
- 普通周只检查全国财政与事件，遇到事件、财政紧急情况重新走完整的中断决策。每月仍做全面评估。核对每月耗时和异常记录。

## 依据和限制

开局思路参考 [1.15 大清初期讨论](https://www.reddit.com/r/victoria3/comments/1xubww0/whats_the_general_guide_for_early_game_china/) 和 [1.15.2 大清发展讨论](https://www.reddit.com/r/victoria3/comments/1y21nqb/qing_optimal_playtrough_guide_needed_1152/)。关于私人施工分配，参照 [Paradox 自主投资说明](https://www.paradoxinteractive.com/games/victoria-3/news/dev-diary-71-autonomous-investment-in-1-2)，以实机读数校准。

[鸦片战争的社区方案](https://www.reddit.com/r/victoria3/comments/1x4cgoo/how_to_avoid_the_opium_war_as_qing/) 涉及不同版本。本机 `common/treaty_articles/17_prohibit_trade_with_global_market.txt` 明确限制广州体制下的禁贸条款。触发条件与选项检查本机 `events/opium_wars_events.txt`，粮食变化核对 `common/production_methods/12_subsistence.txt`。
