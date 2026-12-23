# SUMO Agent 本地开发交接

更新于 2026-12-20T17:07:55+08:00（Asia/Shanghai）。仓库与工作目录均为 `D:\SUMO Agent`。请在**这份本地工作区**恢复，单独拉取 main 会缺少关键代码和测试证据。先读 `AGENTS.md`、本文和 `AGENT_LEARNINGS.md`，再看 Git 差异与报告。用户本次仅授权保存交接，完成即停止，未授权继续开发或提交。

## 开发阶段与范围

目标是让用户通过自然语言多轮完成 SUMO 任务。模型通过 API 调用，无微调。LangChain 负责结构化决策，业务服务负责会话、资源、参数校验、预览和写入确认。当前**已改正式后端、未提交**。最新开发任务是分阶段披露 Skill，验证范围仅限路网下载。正式 X 测试严格通过 53/56，尚有三例未闭环。现停在结果复核和下一轮方案讨论，无正在执行的修复。

- 基线架构为 Vue 3/Vite → FastAPI `backend/api/app.py` → DialogueService/MySQL → DialogueEngine/TurnPlanner → Flow/Action → NetworkJobManager/Worker → 显式注册的 SkillRuntime → SUMO/OSM 及版本化产物。保留 E_Agent 记忆、挂起与恢复、六个自然月滑动空闲超时、按 user_id 和 Session UUID 隔离。显示编号用于查找，不能用来授权访问。
- 业务已有路网生成（双向网格及六种真实区域）、路网查询和八类编辑、七种车流生成、车流查询与修改。支持受控路径、上传及会话资源发送。新的独立任务不得静默继承旧文件，明确选中且有可靠关联的车流可解析源路网。输出目录、直接输入关联、原件保护和背景规则见 AGENTS.md。查询与修改的可视化、资源卡片、复制等前端能力本轮未改未验。
- 早期 H–N 比较后采用按需专业复核思路。当前已有专业复核入口，不等于每次都调用多个模型。道路施工影响、电动车排放和信控算法对比是后续产品设想，未在本次实现。当前明确推迟 Query 改写、选错 Skill 后自动换 Skill，未新增 Deep Agents 或专门的 LangGraph 编排。不要并行保留两套规划器。
- 历史迁移已处理 user_id、资源与区域输入，见 `workspace/migration-backups` 及一次性迁移脚本。不要因旧交接而重复迁移、清空业务库或移动用户原件。历史测试与旧方案不代表当前工作树通过。

## 本轮正式代码与决策链

1. `backend/plan/planner.py` 的 `TurnPlanner.predict` 进入新文件 `backend/plan/disclosure.py::plan_turn`。`context_builder.py::context` 提供当前任务、挂起任务、焦点及经路径处理的用户信息。`turn_plan.jinja2` 配合 `catalog()` 在首阶段提供 13 项 Skill 名称及简介。`Selection` 约束返回结构，仅保留 task/chitchat 轨道。首阶段不把全量操作参数交给模型。
2. `read_skill` 读取被选中 Skill 的 SKILL.md 正文，限定 references/assets 的文本类型与大小（单文件 32768 字节），不执行文档代码。`choose_operation` 处理多操作选择与补充材料，`scope`、`schema.py::slot_schema(..., include=...)` 仅为当前操作生成可写参数。真实路网说明精简至 `backend/sumo_skills/real-network-generation-skill/SKILL.md`，运行细节迁入 `references/runtime.md`。不能把它当成对整个目录的任意读写权限。
3. `_structured` 通过 LangChain function_calling 严格结构化输出，动态追问或提交，校验反馈有界（最多两次尝试）。`make_plan` 形成内部命令。已去掉旧 `build_decision_schema`、`decision_to_plan` 及相关旧结构。`specialist.py::review_plan` 复核仅接收允许字段，路网生成不经这一复核。后续还收紧了车流生成方法的参数范围，尚未做车流实测。
4. `backend/plan/turn_plan.py` 的 `TaskTurnPlan.question`、`backend/engine/dialogue_engine.py` 中围绕 `run_with_paths` 设置并重置的澄清上下文、`backend/plan/agent.py` 共同衔接动态追问与已有渲染。`backend/service/path_inputs.py` 与 `area_files` 处理区域文件、当前轮与继续任务的区别。文件提示、确认及执行结果仍有程序生成内容。模型无法代替用户确认写入。
5. `backend/domain/quantities.py` 按目标字段提取有符号的数值并换算。下载半径 300 米用 0.3 公里，查询半径 0.3 公里用 300 米，负值保留符号交给范围校验。`parameter_sources` 保存明确输入的证据，支持的字段见该模块。校验失败反馈后可继续澄清，合法提交进入预览与服务端确认，之后由 Skill 执行、检查产物。避免因辅助字段或测试脚本预排轮数误拦合法任务。

## 测试证据和边界

`tests/results/acd_network/production_x_verified/report.md` 列出全部 56 条用户输入序列与判定，`results.json` 及同目录逐例记录用于追查。该目录被 Git 忽略，本机保留。`tests/production_x.py` 复用 `acd_network` 与 `acd_score.matches`，调用真实 qwen3.5-plus、正式对话引擎和确认逻辑，用户按脚本补充并确认，隔离任务管理器检查一次提交与实际参数。`tests/production_x_report.py` 用确认参数经 `SkillRuntime.invoke` 执行回放，使用固定地名解析及离线 OSM 响应。决策合格的 53 例回放均成功。不能据此声称验证了在线下载或业务数据库写入。

| 入口（各 8 例） | 严格通过 | 输入内容举例 |
|---|---:|---|
| 简化网格 | 8 | 横纵路口各 3 个，间距 100 米，每方向 1 车道 |
| bbox | 8 | 西南角 116.399,39.899，东北角 116.402,39.902 |
| coordinate_radius | 8 | 经度 116.4005，纬度 39.9005，半径 300 米，含负值纠正 |
| place_area | 6 | 多轮按地名下载，使用 Controlled offline district |
| polygon | 7 | 使用边界.geojson，含换错文件后纠正 |
| od_extent | 8 | 用范围.csv 内 OD 坐标确定区域 |
| taz_extent | 8 | 用交通分区 GeoJSON 确定范围 |

严格总计 **53/56（94.64%）**，单轮 14/14，多轮 **39/42（92.86%）**。用同一批题调试过操作选择和说明，未证明新问题能稳定达到 95%。早期 H–N、ACD、EFGH、原型 X 的评分、模型暴露内容与本次有差异，不能混算。未验证浏览器完整操作、在线 OSM/地名服务、业务库落库、其余五类业务或工作树全量回归。

### 已知失败及建议的下一步（待用户确认）

1. 先只读逐轮记录。`place_area-3` 与 `place_area-6` 在泛化请求 → 指明按地名 → 给出地名后仍问地名。`polygon-8` 已明确按多边形下载，先给错 CSV 再换正确 GeoJSON 后仍要求文件。三例都未进入确认，状态仅见 `network_type=real`，缺少 `area_mode`。不能直接归咎于 SUMO、模型能力或模拟地名。
2. 获准后，跟踪 `choose_operation → make_plan → 下一轮 context`，核对缺参时是否保留明确目标及有效字段。对照 `area_files`、`path_inputs.py`、`network_policy.py` 检查替换文件后绑定与错误的清除范围。优先复现三例并增加离线回归，避免将样例写入提示或放松授权。
3. 用新中文地名、换文件和中途改意图的独立问题复测，分开统计模型决策、确认提交与 SUMO 执行。其他业务回归另等授权。旧记录中的 2026-12-19 隔离后端 563 项、另 12 项专项、前端 31 项与构建及六类真实模型冒烟均早于本轮，不能当作本版验证。

## 复核方法与环境

Windows PowerShell 5.1，使用现有 `.venv\Scripts\python.exe`、UTF-8，无需自定义 Profile。已装 langchain 1.5.2、langchain-core 1.8.5、langchain-openai 1.8.5、pydantic 2.14.4、loguru 0.8.0。未新增依赖。真实调用依赖已有本地模型配置，执行回放需 SUMO 原生工具。勿读取或输出密钥。日志沿用 Loguru 控制台与 `backend/log/app.log`，测试隔离日志。交接时曾观察 8000/python、5173/node 监听，未验证进程归属与健康，复用前核对，不重启或停服。

以下为开发时执行的命令，交接未重新运行模型或测试。X 无参数会复用已有 JSON，指定用例会改写相应用例记录，报告脚本也会覆盖结果。复测前保护基线，勿把缓存命中当新调用。测试脚本设置独立 LOG_DIR、LOCAL_INPUT_ROOTS。最后一行是专项命令，建议用独立 PowerShell 窗口运行，避免环境变量影响正式服务。

```powershell
Set-Location -LiteralPath 'D:\SUMO Agent'
.\.venv\Scripts\python.exe -X utf8 tests\production_x.py
.\.venv\Scripts\python.exe -X utf8 tests\production_x_report.py
$env:LOG_DIR="$env:TEMP\px-test-logs"; $env:PYTHONPATH="tests;."; .\.venv\Scripts\python.exe -X utf8 -m unittest test_planner test_flow_extension.ExtensionTests.test_nested_or_extra_task_fields_retry_before_execute test_two_track_schema.TwoTrackSchemaTests.test_internal_plan_contains_only_task_and_chitchat test_two_track_schema.TwoTrackSchemaTests.test_selection_has_no_commands_or_slots test_two_track_schema.TwoTrackSchemaTests.test_only_selected_operation_fields_are_writable test_network_flow_v2.NewNetworkFlowTests
```

最终专项 unittest **18 项通过，3.493 秒**，包括分阶段结构、字段范围、半径 300/1500/-300 米及路网流程。`tests/structured_fakes.py::stage_fixture` 将部分旧夹具转为分阶段结构。调整测试文件不表示该文件所有用例均执行。后续获准全量回归时使用 `.venv\Scripts\python.exe -B tests\run_isolated_mysql_suite.py`（仅隔离 MySQL）、`node --test tests/frontend_upload_regression.mjs` 和 `npm --prefix frontend run build`，不在业务库跑测试。

## Git 和恢复

- 分支 `main` 跟踪 `origin/main`，交接时本地引用领先/落后 0/0，无暂存或冲突，未联网刷新。HEAD `7cea7eb` 第10次提交 自主Agent工作机制重构。此前 `3dd0d05` 第9次提交 Agent工作机制重构、`8de096f` 第9次提交 车流修改功能优化、`e328307` 第8次提交 项目代码二次重构、`519fe2d` 第7次提交 车流生成功能二次优化、`a417d56` 第6次提交 车流生成功能优化。
- 本次交接前已有 17 个受跟踪修改。正式代码 10 个为 `backend/engine/dialogue_engine.py`、`backend/plan/{agent,context_builder,planner,schema,specialist,turn_plan}.py`、`backend/prompts/jinja2/turn_plan.jinja2`、`backend/service/path_inputs.py` 和真实路网 `SKILL.md`。测试 7 个为 `tests/structured_fakes.py` 和 `tests/test_{demand_flows,flow_extension,flow_interactions,network_flow_v2,planner,two_track_schema}.py`。
- 未跟踪且运行或复测必需的有 `backend/plan/disclosure.py`、真实路网 `references/runtime.md`、`tests/production_x.py` 和 `tests/production_x_report.py`。还保留 `tests/acd_{deep,network,score}.py`、`tests/efgh_{audit,files,network,probes,score}.py`、`tests/radius_disclosure.py` 和 `手动测试/`。请勿清理或仅凭 git diff 判断文件是否齐全。
- 本地交接仅更新 `AGENTS.md`（常驻约束 1740 → 1836 字符，补充披露与参数保真）、`AGENT_LEARNINGS.md`（经验与证据）、`HANDOFF.md`（现状）。全局 `AGENTS.md` 0 → 0 字符。全局配置与 Skill 未改，版本控制及既有备份情况未核实。按用户要求所有改动保留在工作区，未暂存、提交、推送或远程备份。
- 可访问的早期对话主要为用户消息、截图和部分开发记录，部分助手回复、历史命令输出及各次原始环境无法完整还原。当前状态以源码和可复核的本机报告为准。新窗口先执行 `git -c core.quotepath=false status -sb`、`git log -1 --oneline`、`git diff --stat` 和 `git diff --check`，另读上述未跟踪文件。不要据交接计划自行开工。
