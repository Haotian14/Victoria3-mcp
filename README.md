# Victoria3-mcp

本地单机自动游玩程序。策略、状态判断和执行核验全部在 Python 代码及 JSON 配置中。运行时无需 Codex、模型服务或 API 密钥。仅使用本仓库的 MCP 游戏接口，不使用截图、计算机视觉或模拟键鼠。游戏安装目录保持原样。

## 一键开局

本机使用 Windows、已登录的 Steam、Victoria 3 1.15.3、Python 3.12 和已编译的桥接层。首次搭建见下方「构建与运行」。在仓库根目录运行

```powershell
python scripts/campaign.py new
```

默认从 1836 年大清原生新局自动玩到 1936 年 1 月。命令启动独立后台进程后返回，关闭聊天或启动它的终端不影响运行。请保持电脑和游戏运行。默认不会替换已经打开的战役。若上一局仍停在本程序已核验的独立存档处，可用 `python scripts/campaign.py new --replace-saved` 安全重开。

大清开局优先和平发展和建造力。关税只能尝试减少进口依赖。若鸦片危机仍触发，程序核对统一度和真实选项后选择让步，避免主动启动对英冲突。让步有长期民生和军力代价，详见[和平开局实测](docs/campaign-validation.md#鸦片危机的和平优先策略)。

| 操作 | 命令 |
|---|---|
| 查看进度和日志目录 | `python scripts/campaign.py status` |
| 查看活动日志、处理理由与最近结案 | `python scripts/campaign.py journal` |
| 当前月结束后暂停并退出控制进程 | `python scripts/campaign.py stop` |
| 等下一个年度独立存档写完后停止，方便关游戏 | `python scripts/campaign.py stop --at-save` |
| 继续上次战役 | `python scripts/campaign.py resume` |
| 原生新局先验证五年 | `python scripts/campaign.py new --until 1841 --label trial` |
| 从同一局继续到十年 | `python scripts/campaign.py resume --label trial --until 1846` |
| 查看逐年建造力、实际施工及投资池 | `python scripts/campaign_report.py --construction` |
| 查看危机选择、战争、禁烟进度与领土证据 | `python scripts/campaign_report.py --opium` |

暂停请求在本月已发出的动作核验完成后生效。用 `status` 确认停止。游戏仍开着时能从暂停日继续。游戏进程已退出时，从最近能验证的磁盘存档恢复，最多可能回退至更早的独立副本。原生新局首个年度存档写完前请保留游戏进程。未能确认的写操作会安全暂停，详见[战役运行说明](docs/campaign.md)。

[百年复盘后的离线验证](docs/qing-capacity-offline.md) · [上局百年复盘](docs/qing-peace-1936.md) · [同版本实测记录](docs/campaign-validation.md) · [项目交接](docs/next-session.md) · [控制与决策流程](docs/refactor-2026-12-12.md)

## 怎么接上游戏

sts2 是 .NET 游戏，注入后靠反射就能读写对象；维多利亚 3 是 Paradox 的 C++ 引擎（Jomini），没有符号。
项目桥接层使用游戏界面的数据系统。

- 读：界面文本里的 `[GetMetaPlayer.GetPlayedOrObservedCountry.GetGDP]` 这类表达式，桥接层直接求值；
- 写：界面按钮 `onclick = "[Execute(Law.StartEnacting)]"` 背后的命令，桥接层用同一条路径执行。

动作仍需经过游戏规则。法律走推行流程，建造进入队列，研究进入研究槽。
逆向细节与踩坑见 [docs/bridge.md](docs/bridge.md)。玩家能做的全部操作（界面按钮背后的游戏命令）及打通进度见 [docs/actions.md](docs/actions.md)。

| 里程碑 | 内容 | 状态 |
|---|---|---|
| 1 指令通道 | V3Bridge.dll 注入，控制台命令、数据系统读取与执行，特征码定位 | ✓ |
| 2 时间与存档 | 暂停、调速、推进到指定日期；自动战役按年存档 | ✓ |
| 3 快速读状态 | `observe.py` 经桥接层 1.5 秒读全局面；存档解析作兜底 | ✓ |
| 4 动作 API | 税率、研究、法律、改组政府、建造、生产方式，执行前后各读一次确认 | ✓ |
| 5 策略层 | 建造、生产方式、研究、法律、税率、事件、机构、州法令，规则在 `strategy/`、参数在 `data/strategy.json`（含国家档案 `country_profiles`） | ✓ |
| 6 runner 与 MCP | 每月决策一次；推进时间时每秒检查事件；`play` / `step` / `advise`；每局写 `logs/runs.jsonl` | ✓ |
| 7 自测 | 大清与普鲁士各跑十年：GDP 分别比不干预的基线高 5% / 7%（v4），过程见 docs/strategy.md | ✓（持续改进） |
| 8 玩家操作覆盖 | 从界面抽出的 266 条玩家命令：172 条已在游戏里跑通；其余 86 条已接且逐条实测受限，8 条未接；见 docs/coverage.md / coverage-test.md | ✓（进行中） |

## 架构

```
campaign.py ──MCP──> agent (Python)                      V3Bridge.dll（游戏进程内，C++）
                      observe.py  实时局面  ──HTTP──>      127.0.0.1:8766
                      actions.py  玩家动作                  ├ /console    控制台命令
                      game.py     启动 / 时间 / 存档        ├ /data/read  界面表达式求值
                      strategy/   决策                      ├ /data/exec  界面命令（onclick）
                      state.py    解析存档（兜底）          └ /data/list  界面列表逐项求值
```

## 策略从哪来

全部写在 `src/agent/strategy/`，参数在 `src/agent/data/strategy.json`，细节与来源见 [docs/strategy.md](docs/strategy.md)。

| 模块 | 每月做什么 |
|---|---|
| `growth.py`、`allocation.py` | 按实际施工账单、国库余量、私人投入和在建项目估算公私施工空间。按点数约束短项目和候补队列。 |
| `construction.py`、`industry.py`、`materials.py` | 按供需、就业和接入条件选州。反算下一批框架升级的铁、工具等缺口，计入在建、空缺岗位与整州转换。 |
| `production.py` | 分批评估生产方式升级。大学、行政楼和建造部门分别核算非商品产出及新增材料。 |
| `research.py` | 大清根据科技剩余成本、前置、改革、国防与工业需求择项。接近完成时再排下一项。 |
| `politics.py`、`plan.py` | 按支持者、合法性、行政负担和实际通过概率组阁、立法。对受阻改革和外交拒绝设置冷却。 |
| `budget.py` | 估计现金能承担的支出和赤字周数，在民生、财政与扩建之间选择税级。 |
| `events.py`、`qing.py` | 逐项过滤事件开销，识别会切换国家的选项、农奴赎回修正、立法检查点和禁烟日志。 |
| `institutions.py`、`decrees.py` | 预留机构成本、饥荒救济和教育法令所需行政与权威。 |
| `diplomacy.py`、`defense.py` | 核对条款方向、交战状态、动员、登陆目标和白和条件。拒绝不明条款及未经核实的军事承诺。 |
| `subsidies.py`、`privatization.py` | 查看真实工资及现金流，限制补贴风险并开放合适的产业给私人投资。 |
| `consumption.py`、`trade.py` | 按权威、财政和民生选择消费税，结合商品价格和买卖单调整关税。 |
| `expansion.py` | 估计并入州的新增行政负担。 |

## 数据从哪来

| 来源 | 产物 | 用在哪 |
|---|---|---|
| 桥接层（界面表达式） | 实时局面：国库、收支、GDP、市场价、各州人口与建筑、法律、科技 | 每月决策 |
| `game/common/` 脚本定义 | `data/*.json`：商品基准价、建筑、生产方式（投入 / 产出 / 雇佣）、科技与前置、法律 | 建筑经济账、科技与法律规划 |
| `game/localization/` | 中英文名 | 界面名字 → 游戏 id |
| 存档（`*.v3`，文本格式） | 完整局面 | 兜底、核对（解析约 20 秒） |

刷新静态数据（游戏更新后）：`python tools/extract_gamedata.py`；刷新玩家操作清单：`python tools/extract_actions.py`

## 环境要求

| 依赖 | 版本 |
|---|---|
| Victoria 3 | 本轮验证使用 1.15.3（Steam appid `529340`），Steam 客户端在运行。游戏版本需匹配静态数据 |
| VS Build Tools + C++ 工具集 | 编译桥接层 |
| Python | 3.12+ |

## 构建与运行

```powershell
.\src\V3Bridge\build.ps1                       # 编译 bin\V3Bridge.dll
python -m pip install -r src\agent\requirements.txt
.\scripts\launch.ps1                            # 不经启动器开游戏（-debug_mode）、注入、等桥接层就绪
```

`launch.ps1` 支持 `-NewTag CHI` 新开大清战役、`-Save <存档名>` 载入指定存档、`-Restart` 先关掉正在运行的游戏、
`-Attach` 只给已运行的游戏注入、`-NoNotifications` 不弹窗不自动暂停。

### 单独调用 MCP 工具或短期诊断

自动战役入口已串联这些工具。单独调试时，游戏未运行可调用 `new_game(tag="CHI")` 直接新开大清战役。用 `get_state()` 核对开局，`advise()` 预览，再用 `play(months=12, label="qing-test")` 推进一年。等游戏写完年度自动存档后，调用 `checkpoint(label="qing_test_1837", date="1837.1.1")` 单独保留副本。

已有战役时，`new_game` 默认拒绝重开。`restart=true` 会关闭正在运行的游戏，未保存进度会丢失。先确认当前局已存好。新开战役本身不会立即生成 1836 年 1 月 1 日的磁盘文件。

从命令行接续已经打开的游戏也可以。

```powershell
python scripts/play.py --months 12                                      # 接着当前局面玩一年
python scripts/play.py --save v3mcp_qing_test_1837 --months 12         # 重启并读取上例的副本
python scripts/play.py --baseline --months 12                          # 当前局不干预对照
python scripts/play.py --advise                                         # 只看本月计划
python scripts/check_clock.py                                           # 时间与存档的验收
```

本机旧模板 `v3mcp_start_1836.v3` 来自 1.13.11，在 1.15.3 载入时初始经济数据已有差异。同版本对照均使用 `new_game`。
每次 `play` 在 `logs/runs.jsonl` 追加一行：逐月的 GDP、国库、结余、建造力、生活水平、识字率、人口与动作统计。

## MCP 工具

仓库根目录的 `.mcp.json` 已注册 MCP server。

| 工具 | 说明 |
|---|---|
| `new_game(tag?, restart?)` | 原生 1836 新局，默认大清。停在开局并校验日期、国家 |
| `checkpoint(label, date, country?, source?)` | 从本地 `autosave` 或 `autosave_exit` 核对国家、日期和版本，创建独立副本，遇到重名会拒绝 |
| `play(months, save?, tag?, baseline?, label?)` | 自动玩若干个月，可标记本轮结果。返回首尾指标、动作统计与最后 40 条日志 |
| `step()` / `advise()` | 走一个月的决策 / 只看计划不执行 |
| `get_state()` / `query(text)` | 实时局面 / 求任意界面表达式 |
| `act(kind, ...)` | 手动下发一个动作：`set_tax` `research` `enact_law` `build` `set_pm` |
| `launch_game(save?, restart?)` / `health()` | 启动游戏并注入 / 桥接层状态 |
| `search` `lookup` `rank_buildings` `building_economics` | 查游戏定义、算建筑经济账 |
| `country_state` `save_summary` | 解析存档（兜底，慢） |

测试：`python -m pytest tests`（不需要游戏）

## 桥接层接口

```
GET  /health                       存活状态与定位到的游戏函数
POST /console?cmd=                 控制台命令
POST /data/read?text=              界面表达式文本求值："[GetMetaPlayer.GetPlayedOrObservedCountry.GetGDP|2]"
POST /data/exec?stmt=              执行界面命令："Execute(Building.QueueConstruction)"
POST /data/list?list=&fields=      界面列表逐项求值（fields 以 \x1f 分隔）
     &p0=&i0=&p1=&i1=...           上下文路径：逐层取列表项（州 → 建筑 → 生产方式组 → 生产方式）
POST /gov/reform?list=&igs=0,1,3   改组政府：igs 是改组后全部在朝集团在 list 里的下标
```

游戏侧失败是 HTTP 200 + `ok:false`（附游戏给的原因）。开发用的 `/trace`、`/mem`、`/call`、`/data/eval` 见 docs/bridge.md。

## 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `V3MCP_STRATEGY` | `src/agent/data/strategy.json` | 可选完整策略文件 |
| `V3MCP_GAME_DIR` | 从 Steam 库自动找 | 游戏安装目录 |
| `V3MCP_USER_DIR` | `Documents\Paradox Interactive\Victoria 3` | 存档、日志所在目录 |
| `V3MCP_PORT` | `8766` | 桥接层端口（launch.ps1 传给游戏进程） |
| `V3MCP_URL` | `http://127.0.0.1:8766` | Python 侧的桥接层地址 |
| `V3MCP_BRIDGE_LOG` | `logs\bridge.log` | 桥接层日志 |

## 目录结构

```
src/V3Bridge/        桥接层 (C++)：注入后在主线程执行控制台命令与界面表达式
src/agent/           Python：桥接层客户端、实时局面、动作、runner、MCP 入口、存档解析
src/agent/strategy/  全部决策逻辑
src/agent/data/      静态数据（tools/ 生成）与策略参数（strategy.json，手写）
scripts/             启动、游玩、验收脚本
tools/               数据抽取脚本
tests/               单测（构造的数据，不需要游戏）
docs/                逆向记录（bridge.md）、策略说明（strategy.md）、玩家操作清单（actions.md）、
                     覆盖进度与缺口（coverage.md）、
                     下一会话交接与 prompt（next-session.md）
```

## 边界

- **仅用于单机游玩。** 不支持、不用于多人与铁人模式（游戏在这两种模式下也禁用控制台）。
- 启动时可在用户目录的 `pdx_settings.json` 设置年度自动存档。`checkpoint` 在用户存档目录写入新副本。游戏安装目录保持原样。
- 游戏更新可能让特征码失效（`/health` 的 `error` 会说明哪一步没找到）或让 `data/` 过期 —— 重新跑 `tools/`。
