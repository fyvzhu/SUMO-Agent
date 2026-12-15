# SUMO Agent 开发交接

更新时间：2026-12-15T13:29:32+08:00（Asia/Shanghai）。仓库和工作目录：`D:\SUMO Agent`，原生 Windows，PowerShell 5.1.26100.10248。

## 1. 先读此处：恢复目标与当前授权

- 产品目标：基于 E_Agent 的多轮澄清、记忆、意图分流、任务挂起/恢复和空闲超时机制，构建通过收集参数调用受控 SUMO Skills 的自然语言交通仿真平台。
- 当前阶段：道路生成/下载、查询、八类修改、可视化、独立背景处理、七种车流生成已实现；最新背景可靠性/双输出日志改动已完成并验证。
- **没有正在等待继续编写的已授权业务功能。下一项候选是重新设计随机车流轻/中/重分级，目前仅讨论，未获实施确认。** 不要把容量标定当成已经实现，也不要自动开始改车流策略。
- 本次用户仅要求本地 wrap-up：只新建根目录 AGENTS.md、AGENT_LEARNINGS.md、HANDOFF.md；不改业务代码、不改全局文件/Skill、不启动子智能体/训练、不执行 git add/commit/push、合并或远程备份。交接完成后停止。
- 必须保留现有未提交改动。长期规则读 AGENTS.md；已验证经验、失败方案与适用条件读 AGENT_LEARNINGS.md；用户教程在 md文档/教程.md。
- 来源边界：可访问的用户需求、压缩上下文、当前源码和落盘结果已核对。早期助手完整逐轮讨论/部分临时终端输出不能逐字恢复，不推测没有证据的进度。旧报告中的背景失败判定已经过时，见下文。

## 2. 架构、入口与关键契约

```text
Vue 3 / Vite
  → FastAPI router + user_id/session_id
  → DialogueService / MySQL DialogueStateRepository
  → DialogueEngine → TurnPlanner（受约束工具调用）
  → CommandProcessor + FlowExecutor + 领域 FlowPolicy / ActionRunner
  → NetworkJobManager / Worker（持久化 JobRecord、NetworkRecord）
  → SkillRuntime → 显式 SkillRegistry + SKILL.md loader
  → SUMO 原生工具、OSM/Nominatim/Overpass
  → 受控 outputs、manifest、资源下载/可视化
```

- 启动入口：backend/api/app.py（FastAPI lifespan 初始化数据库、运行时、JobManager、上传存储与对话引擎）。本地单进程原型，不是分布式工作队列；只运行一个 ASGI worker。
- 配置：backend/config/config.py，项目根 .env 由配置层读取；**只使用本机已有凭据，不输出或复制**。变量名包括 DATABASE_URL、LLM_MODEL、LLM_BASE_URL、LLM_API_KEY、SUMO_HOME、NETCONVERT_BINARY、OUTPUT_ROOT、UPLOAD_ROOT、WORKSPACE_ROOT。
- 规划：backend/plan/planner.py::TurnPlanner、schema.py、turn_plan.py。使用 strict function_calling，扁平 routes/commands 转成内部 TurnPlan，最多一次结构纠正重问，无效计划不执行。两轨 task/chitchat，当前不含 knowledge；知识解释归 chitchat。
- Prompt：backend/prompts/jinja2/turn_plan.jinja2 保留“任务说明、规则、Task结构、Chitchat结构”；不要恢复很长的分流/严格协议堆砌，也不要删掉必要结构说明。
- 业务 Flow：backend/flow_config/user_flows.yml 注册 real_network_generation（界面名“路网生成”，涵盖真实/简化）、network_query、network_edit、traffic_generation；另有 onboarding。系统挂起/恢复话术在 system_flows.yml。
- 会话：backend/domain/state.py::Session/DialogueState 与 backend/service/dialogue_service.py::{create_session,list_sessions,delete_session,handle_message}。对外 user_id，内部 sender_id/数据库旧字段继续兼容；不同 Session 不继承工作上下文。
- 生命周期：CommandProcessor._handle_start_flow 挂起原任务；FlowExecutor._advance_until_action 在新 Flow 结束时恢复 paused task，调用 policy.on_resume 并发出继续提示。恢复不能自动代替用户确认。DialogueEngine._prepare_session 检查严格 >3600 秒滑动空闲超时，上传路径也覆盖；历史读取/切换不延长 TTL。
- 输出：OutputStore.allocate 默认 `outputs/<清洗user_id>__<owner哈希前12位>/<session_id>/output_YYYYMMDD_HHMMSS_ffffff/`；默认 manifest.json，真实文件 real_network_<时间>.osm.xml/.net.xml，简化 simplified_network_<时间>.net.xml。背景稍后附加 POLY；车流 traffic_<时间>.rou.xml。自定义输出目录经 allocate_custom/resolve 与 outputs/.bindings 绑定，使用独立时间 manifest；不覆盖原文件。
- 上传：backend/uploads/store.py、traffic_inputs.py、service/upload_service.py、task/flow/uploads.py、traffic_objects.py。绑定用户/Session/Task/角色、摘要与源 NET SHA；仅服务端把资源 ID 解析成路径。正式实现不允许导入 tests。

## 3. 已完成与验证范围

| 功能 | 当前实现与关键位置 | 验证边界 |
| --- | --- | --- |
| 三栏界面/Session | frontend/src/components/{SessionPanel,ChatPanel,ResourcePanel,Workspace}.vue；api/router/chat_router.py；左新建/切换/删除，删除会话保留资源文件/Jobs | API、竞态、TTL、前端及浏览器均有证据 |
| UI约定 | 标题“SUMO 智能交通仿真平台”，Agent标识靠右；紧凑字体间距；用户图片 frontend_materials/用户.png；无 Turn、“你”、重复新对话按钮 | 前端15项及构建通过 |
| 真实路网 | real_network.py；六种 bbox/place_area/coordinate_radius/polygon/od_extent/taz_extent，place_radius仅旧任务兼容；无人为400km²上限 | 六模式执行/上传/原生工具测试；不能据此保证任意整城每次下载成功 |
| 简化路网 | simplified_network.py；固定双向、nx/ny/road_length_m/lanes；--grid.attach-length 等于道路长度，不改前端称谓 | 保留延伸边界，网格查询/编辑及浏览器通过 |
| 名称与查询 | network_names.py 保留 --output.street-names/确定性名称映射；network_query.py、query_execution.py；按名字/精确ID/地点范围解析 | 不把 Edge ID 改中文；歧义须澄清，名称解析失败不扩选整条路 |
| 八类编辑 | skill_runtime/edit_models.py、network_edit.py：set_speed、delete_edges、set_lane_count、set_permissions、set_oneway、set_connections、crop、add_edge | 新版本、不改源；完整参数可直接进入确认，缺参继续收集；原生回归 |
| 共享处理/校验 | network_processing.py::condition_network：连接修复、按显式允许转向的最大弱连通核心，辅助车型边保留；结构/SUMO加载/连通性/严格路径探测 | 真实生成默认取核心；网格和编辑策略保留目标道路，不保证任意OD可达；结果留后台 |
| 交互可视化 | network_visualization.py、visualization_models.py、NetworkViewer.vue；缩放/平移/道路命中/车道连接/PNG、目标预览及实际差异 | 计划预览绑定 task/session/plan fingerprint/source SHA；bbox预览按实际完整Edge相交规则，已测试 |
| 独立背景 | background.py + worker.py（见下一节） | 原生polyconvert/SUMO、缓存/失败/重启/父子竞态，以及小范围真实OSM验证 |
| 七类车流 | traffic_generation Flow + 七个 traffic-*-generation-skill；数据角色、单位、版本、来源严格绑定 | 七方法缺参及完整路径历史联调共14个SUCCESS；最新312项回归包含所有车流测试 |
| 日志 | infrastructure/logging.py::{configure_logging,InterceptHandler,redact}；app.py 早期配置 | 控制台＋backend/log/app.log、10MB/7天、调用栈/真实位置/关联编号/脱敏，测试通过 |
| 正式源码独立性 | tests/test_runtime_independence.py 在不含tests副本中加载12个Skill、执行网格/查询/编辑/可视化/车流/应用启动 | 已纳入完整回归，不能因发布忽略tests导致运行失败 |

查询 operation：summary/search_roads/road_details/search_junctions/lane_details/connections/compare/validate/visualize，契约见 QueryRequest。选择资源本身只设置对象，不立即启动查询。按实际文件名或UUID在当前用户/Session成功资源中精确解析，不猜近似资源。

### 最新背景规则（覆盖旧完成报告）

1. 道路下载、转换与必要校验成功即由 Worker._finish 发布 SUCCESS；背景任务没有独立前端 Job/处理状态，不阻断道路或占用道路信号量。
2. API Worker 调 SkillRuntime.invoke(..., defer_background=True)；real_network.py 只完成道路并记录 background pending。直接 CLI/Runtime 调用默认仍自动准备背景，使用独立预算，失败仍保留道路成功。
3. Worker._schedule_background/_prepare_background 以独立并发1执行；_background 检查点放内部记录，public_metadata 不公开诊断。正常关闭保留 pending，start 重启继续。failed不会无期限自动重试。
4. 工具预检查 preflight 检查 polyconvert、sumo、typemap及版本；版本检查失败取消/等待兄弟任务。prepare_result_background 复用完整地图来源或缓存，否则单独下载场景。道路专用Overpass偶然有场景标签不算完整。
5. 转换缓存 key 绑定 OSM/NET内容、工具版本与typemap；校验摘要和TTL，缓存命中仍通过实际 SUMO 共同加载。空背景合法；只有通过加载的图层才附加资源。
6. 编辑若发生在父背景完成前，子背景等待父任务（信号量外、shield）；inherit_background 检查共同坐标框架并按需裁剪。图层经 _publish_layer 临时文件/fsync/原子硬链接发布；故障不能留半个正式文件或破坏原路网。
7. 不向模型/用户暴露 include_background 开关；兼容旧持久参数与旧补充API，但当前UI没有“补充背景”按钮/背景成功失败提示。现成图层的显示复选框/背景查看包仍可使用。
8. 当前默认：SKILL_TIMEOUT_SECONDS=240；道路HTTP_TIMEOUT_SECONDS=45；BACKGROUND_TIMEOUT_SECONDS=120、BACKGROUND_HTTP_TIMEOUT_SECONDS=20、BACKGROUND_ATTEMPTS=2、BACKGROUND_CACHE_TTL_SECONDS=86400；缓存 workspace/cache/background；LOG_DIR=backend/log（Settings默认）、LOG_LEVEL=INFO、LOG_ROTATION=10 MB、LOG_RETENTION=7 days。相对路径按 backend 根解析，见 .env.example。

旧的 tests/COMPLETION_TRAFFIC_BACKGROUND_2026-12-14.md、旧plan名“mandatory-background”曾写“背景失败则整个任务未完成”；这是历史快照，**该成功条件已被上述最新逻辑替代**。test_mandatory_background.py 文件名仍在，但测试已改为道路不受背景失败影响。

### 七个车流 Skill 的当前实际范围

- random：严格边界随机候选，默认泊松、0–3600秒、passenger、seed42；light/medium/heavy 仍是允许普通 Edge 数×0.2/0.8/1.5 的期望小时需求。可覆盖 vehicle_count 或 rate_vph；固定总数用固定N随机时刻，不能把总数称为泊松。
- od_pair：明确起终点/方向、数量或流率，可选 via_edge_ids；中文名称的多候选需澄清。
- geo_od：逐车或聚合经纬度OD，吸附/权限/可达/时间检查，不能静默丢记录。
- taz_od：TAZ XML或分区GeoJSON/完整Shapefile ZIP + OD矩阵，保留字符串编号及前导零；TAZ Edge XML可用于无地理投影网格。
- turn_ratio：入口需求 + 转向比例，每入口每时段和为1且连接存在；真实转向次数可有随机波动。
- detector：routeSampler 对真实观测窗拟合，输入可用候选ROU，禁止同车道同窗重复计数或单车道冒充全断面；dfrouter支持其原生分钟时间和PKW/LKW数据。
- gps：CSV/FCD轨迹，明确时间基准/WGS84或local_xy；每车至少两个不同时间点，全轨迹匹配方向并检查每点覆盖，输出vehicle+depart。默认不补缺段。

文件角色/参数详见 skill_runtime/traffic_models.py、各Skill references/inputs.md、md文档/教程.md第13节。VISUM原生矩阵、无时间trace、自定义vType上传没有作为已交付格式；routeSampler路线拟合/加载也不等于完整仿真观测拟合，GPS没有实测标签时不宣称准确率100%。

合法泊松零需求已有特殊处理：只在构造器确认预期/请求为0时跳过路由空输入，仍做SUMO实际加载；报告和通知如实0辆，不补假车。

## 4. 待确认方案、未验证内容和风险

### 尚未实施：随机分级从Edge系数改为容量/负载标定

用户希望严格边界随机且轻/中/重更符合实际交通程度；最后只要求方案讨论，未授权移植。当前代码仍是上述Edge系数。AgentSUMO的 heavy 仅提高计划需求，不保证拥堵；Edge切分数量与容量不同，此局限不能通过换一组固定系数解决。

已选读本地参考：
- 参考代码/kra35-prismx-agentsumo-main/agentsumo_mcp/baseline/trip_generator.py::_generate_random_od，settings/settings.py::TRAFFIC_RATIOS：原项目按Edge数乘比例，用固定period；不是拥堵验收。
- 参考代码/SimSkill-V1-main/.claude/skills/procedural-memory/quantify-sumo-run-to-run-variability/scripts/probe_capacity.py：逐级需求试跑找流量—负载曲线，结合容量/延误指标标定等级；脚本绑定4×4网格，固定流率/实验参数不能直接套到城市。
- 同目录 gen_demand.py 用 fringe-factor 1000（只是强烈偏好边界，不能作为严格边界保证）；本项目要保留 max 和真实入口/出口验证。
- 参考代码/SimSkill-V1-main/.claude/skills/procedural-memory/model-demand-arrival-process-and-its-effect-on-capacity-and-delay/scripts/arrivals.py：泊松 expovariate 出发时刻参考。
- 参考代码/ASTRA-SUMO-main/plugins/astra-sumo/src/astra_sumo/core/detector_demand.py：边界/可达性/观测核验；ChatSUMO-Agent-main/providers/provider_traffic_generator.py 的 vph 入口也已读，但其固定时段、第一候选或忽略路由错误不能直接照搬。

**下一次先确认的具体方案**：用户仍只给路网＋等级，默认1小时；后台先以小预算逐级试跑测量路网负载，按车型/信号/路由与源NET版本绑定缓存标定结果；用标定小时流率生成严格边界泊松需求；用排队、速度、发车延迟、完成车辆数区别“计划需求”和“实际进入路网的负载”。如 heavy 要求明显拥堵，限定轮数调整并验收，未达到目标则如实给出实际指标。代价是首次标定要多次试跑，改路网/车型/信号须重标定。具体指标、阈值、预算及失败交互尚需用户确认；没有移植或benchmark，不得宣称已实现。

### 已知边界（不是本次回归失败）

- 最新无已知阻塞回归失败；不意味着所有自然语言措辞或任意规模/数据集均已穷尽验证。
- 外部OSM/Nominatim/Overpass会502、限流、超时或返回HTML；不能放宽DTD/实体保护“修复”错误页。大范围背景受120秒预算和资源约束；不保证每次非空背景。
- 小范围联网成功不能外推为佛山禅城区、广州市、深圳市、广州大学城在当前网络下均成功。最新一轮未重新完整下载这四个目标；历史网络诊断可查 tests 中报告，不能当作当前实时可用性。
- 自动加载/结构校验不等于任意OD可通行、全时域拥堵验证、检测器精确拟合或GPS准确率；空场景与失败不同。
- 当前归属哈希是本地隔离，不是生产鉴权；单进程锁/Worker不能直接改多worker部署。不要趁交接改造此范围。
- POLY原子硬链接依赖当前本地文件系统能力；迁移到不支持硬链接的盘/共享存储须重测。
- tests/、参考代码/、workspace/、outputs/、*.log 被Git忽略；当前同一磁盘新聊天可继续用，单独clone最新已提交代码无法得到未提交实现和测试材料。
- 早期全部论文/仓库并未逐行审阅，参考结论限于已列相关源码；无凭据备份，需沿用本机.env。

## 5. 测试证据与可复用命令

交接阶段只读核对已有证据、执行文档检查；**没有重新跑数分钟完整套件或浏览器**。下列是此前开发阶段已实际运行、此次核对的最后结果。

| 验证 | 精确命令（仓库根） | 最后结果及证据 |
| --- | --- | --- |
| 完整MySQL/原生SUMO回归 | .venv/Scripts/python.exe tests/run_isolated_mysql_suite.py | **312/312，失败0、错误0、跳过0**；tests/background_complete_suite.log、network_v2_mysql_result.json；隔离分配新库，不回退业务库 |
| 专项背景回归 | .venv/Scripts/python.exe tests/run_background_mysql.py | 首次审查缺陷有RED证据，修复后当时11/11；后又加源缓存/缺输入/原子stage测试，已并入312项；background_review_mysql_{red,green}.log |
| 双日志专项 | .venv/Scripts/python.exe -m unittest discover -s tests -p test_logging_files.py | 2/2通过；另有test_log_context.py；完整套件亦包含 |
| 前端回归 | node --test tests/frontend_upload_regression.mjs | **15/15，无失败/跳过**；background_frontend_final.log（不要写成不存在的frontend.test.mjs） |
| 构建/语法 | npm --prefix frontend run build；.venv/Scripts/python.exe -m compileall -q backend | 构建通过，background_build_final.log；compileall退出0 |
| 真实外网道路/背景 | .venv/Scripts/python.exe tests/run_background_live.py | 小bbox道路13 Edge、背景140要素、第二次cache hit且字节一致；background_live_result.json。原生SUMO1.26.0；不是整城测试 |
| 真实模型+Vite/API/MySQL+Edge | .venv/Scripts/python.exe tests/run_operations_isolated.py --visualization | 两例（真实/简化）passed、修改Job均SUCCESS、browser_errors=[]；visualization_live_result.json、background_browser_final.log。道路源是含建筑的受控OSM；外网由上一项单独验证 |
| 七方法历史全链路 | .venv/Scripts/python.exe tests/run_operations_isolated.py --traffic | 七种方法各缺参与完整路径共14个SUCCESS、7次ROU下载、浏览器错误空；traffic_live_final_result.json、COMPLETION_TRAFFIC_BACKGROUND_2026-12-14.md；此前全套296/296，现由312项覆盖 |
| 格式 | git -c core.whitespace=blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol diff --check | 通过；LF将转CRLF是提示，不等于空白错误 |

关键测试复用：test_interrupt_resume_scenarios.py（3种任务挂起恢复）、test_session_idle_timeout.py（注入时间，不等待60分钟）、test_traffic_flow.py（七方式收集及三组恢复）、test_runtime_independence.py（无tests源码副本）、test_visualization_api.py、test_background_resilience.py（当前14项）、test_logging_files.py。

初版浏览器测试把道路SUCCESS视为背景已经可用，不符合新契约；live_visualization_e2e.py 现先独立等待POLY资源，再测试背景控制；最终两例passed。不要以恢复同步背景阻断方式让旧断言通过。

环境：项目 .venv Python3.11.15，SUMO/netconvert/polyconvert来自 D:\SUMO（本机测试1.26.0），Loguru0.8.0、NumPy2.4.6。NumPy因routeSampler真实需要在确认缺少后安装过一次；新增记录在new_requirements.txt。最新背景日志改动没有新装依赖。rtree未装，SUMO有暴力查询回退，不必仅为警告重复安装。

## 6. Git工作区：全部仍是本地

- 当前分支：`feature/chat-sidebar-ttl-user-id`，**没有 upstream**。
- HEAD：`91795672a0cdaffdba5f9ef1f9ce35277813ee5e`，提交消息“第2次提交 路网下载、查询和修改skill编写”。
- 前两次：`bd5bf92` “第1次提交 项目重构”；`01cdbf9` “Initial commit”。
- 本地 main、feature/network-modes-skills-upload 和 origin/main 缓存引用都在相同HEAD；当前分支相对本地main提交差为0/0。**没有fetch，不能证明远端最新实时状态**。
- origin保存的公开地址：`https://github.com/fyvzhu/SUMO-Agent.git`；本次没有任何远程操作。
- 无merge/rebase/cherry-pick/bisect进行中，无冲突文件；暂存区为空。
- wrap-up前：47个已跟踪文件修改＋61个按文件展开的未跟踪文件（目录折叠显示会更少）；本次仅新增3个交接文件，原有内容不改、不暂存。未跟踪的新Skill实现及资产都是必要代码，未来提交时不能漏掉。
- tests/参考材料/生成结果受.gitignore忽略，不在下面Git清单；保留本地证据，别在发布时擅自force-add或删除。
- 下列清单为交接开始时核实的工作区，不是声称每行都在最后一次修改中才创建。

### 修改的已跟踪文件（47）
```text
.env.example
README.md
backend/api/app.py
backend/api/router/chat_router.py
backend/api/router/network_router.py
backend/api/router/upload_router.py
backend/api/schema.py
backend/config/config.py
backend/domain/messages.py
backend/domain/state.py
backend/engine/dialogue_engine.py
backend/flow_config/user_flows.yml
backend/infrastructure/logging.py
backend/infrastructure/sumo/errors.py
backend/infrastructure/sumo/network_edit.py
backend/infrastructure/sumo/query_execution.py
backend/infrastructure/sumo/real_network.py
backend/prompts/history_builder.py
backend/service/dialogue_service.py
backend/service/upload_service.py
backend/simulation/jobs.py
backend/simulation/network_operations.py
backend/simulation/resources.py
backend/simulation/worker.py
backend/skill_runtime/models.py
backend/skill_runtime/query_models.py
backend/skill_runtime/registry.py
backend/skill_runtime/runtime.py
backend/sumo_skills/real-network-generation-skill/SKILL.md
backend/task/action/builder.py
backend/task/action/sumo/network_operations.py
backend/task/flow/policies.py
backend/task/flow/uploads.py
backend/uploads/store.py
frontend/index.html
frontend/src/api.js
frontend/src/components/ChatPanel.vue
frontend/src/components/ResourceCard.vue
frontend/src/components/ResourcePanel.vue
frontend/src/components/SessionPanel.vue
frontend/src/components/Workspace.vue
frontend/src/resources.js
frontend/src/styles.css
md文档/教程.md
new_requirements.txt
requirements.txt
启动命令.md
```

### 原有未跟踪文件（61）
```text
backend/api/identity.py
backend/api/router/traffic_router.py
backend/infrastructure/sumo/background.py
backend/infrastructure/sumo/network_visualization.py
backend/infrastructure/sumo/traffic_common.py
backend/infrastructure/sumo/traffic_detector.py
backend/infrastructure/sumo/traffic_generation.py
backend/infrastructure/sumo/traffic_io.py
backend/infrastructure/sumo/traffic_methods.py
backend/infrastructure/sumo/traffic_preflight.py
backend/infrastructure/sumo/traffic_zones.py
backend/simulation/traffic_operations.py
backend/skill_runtime/traffic_cli.py
backend/skill_runtime/traffic_models.py
backend/skill_runtime/visualization_models.py
backend/sumo_skills/network-visualization-skill/SKILL.md
backend/sumo_skills/network-visualization-skill/references/views.md
backend/sumo_skills/network-visualization-skill/scripts/visualize.py
backend/sumo_skills/traffic-detector-generation-skill/SKILL.md
backend/sumo_skills/traffic-detector-generation-skill/assets/counts.csv
backend/sumo_skills/traffic-detector-generation-skill/assets/detectors.csv
backend/sumo_skills/traffic-detector-generation-skill/assets/dfrouter_counts.csv
backend/sumo_skills/traffic-detector-generation-skill/references/inputs.md
backend/sumo_skills/traffic-detector-generation-skill/scripts/generate.py
backend/sumo_skills/traffic-geo-od-generation-skill/SKILL.md
backend/sumo_skills/traffic-geo-od-generation-skill/assets/od.csv
backend/sumo_skills/traffic-geo-od-generation-skill/references/inputs.md
backend/sumo_skills/traffic-geo-od-generation-skill/scripts/generate.py
backend/sumo_skills/traffic-gps-generation-skill/SKILL.md
backend/sumo_skills/traffic-gps-generation-skill/assets/gps.csv
backend/sumo_skills/traffic-gps-generation-skill/references/inputs.md
backend/sumo_skills/traffic-gps-generation-skill/scripts/generate.py
backend/sumo_skills/traffic-od-pair-generation-skill/SKILL.md
backend/sumo_skills/traffic-od-pair-generation-skill/assets/parameters.example.json
backend/sumo_skills/traffic-od-pair-generation-skill/references/inputs.md
backend/sumo_skills/traffic-od-pair-generation-skill/scripts/generate.py
backend/sumo_skills/traffic-random-generation-skill/SKILL.md
backend/sumo_skills/traffic-random-generation-skill/assets/parameters.example.json
backend/sumo_skills/traffic-random-generation-skill/references/inputs.md
backend/sumo_skills/traffic-random-generation-skill/scripts/generate.py
backend/sumo_skills/traffic-taz-od-generation-skill/SKILL.md
backend/sumo_skills/traffic-taz-od-generation-skill/assets/matrix.csv
backend/sumo_skills/traffic-taz-od-generation-skill/assets/zones.taz.xml
backend/sumo_skills/traffic-taz-od-generation-skill/references/inputs.md
backend/sumo_skills/traffic-taz-od-generation-skill/scripts/generate.py
backend/sumo_skills/traffic-turn-ratio-generation-skill/SKILL.md
backend/sumo_skills/traffic-turn-ratio-generation-skill/assets/inflows.csv
backend/sumo_skills/traffic-turn-ratio-generation-skill/assets/turns.csv
backend/sumo_skills/traffic-turn-ratio-generation-skill/references/inputs.md
backend/sumo_skills/traffic-turn-ratio-generation-skill/scripts/generate.py
backend/task/action/sumo/traffic.py
backend/task/flow/traffic_objects.py
backend/task/flow/traffic_policy.py
backend/task/flow/visualization.py
backend/uploads/traffic_inputs.py
docs/superpowers/plans/2026-12-14-chat-sidebar-ttl-user-id.md
docs/superpowers/plans/2026-12-14-mandatory-background-traffic.md
docs/superpowers/plans/2026-12-14-visualization-background-demand-design.md
docs/superpowers/plans/2026-12-15-background-resilience-logging.md
frontend/src/components/NetworkViewer.vue
md文档/车流生成方案.md
```

本次新增：AGENTS.md、AGENT_LEARNINGS.md、HANDOFF.md。不应执行commit/push来“满足Skill默认备份”；用户本次明确禁止，均为**本机持久保存、未提交未远程备份**。

## 7. 新会话恢复步骤与后续顺序

1. 在 `D:\SUMO Agent` 打开新的Codex聊天，先明确调用 resume-work，并要求完整读取 AGENTS.md、AGENT_LEARNINGS.md、HANDOFF.md，核实git status/HEAD，保留未提交代码。仅新开聊天不应假定业务功能还未完成。
2. 若要继续开发，先与用户确认第4节容量标定的指标/预算/交互；尚未授权时只讨论，不动 traffic_common.py::demand_rate/departures、traffic_methods.py::random_demand 或Flow。之后获授权再完善方案、复用测试和原生SUMO试跑。
3. 若新反馈是具体Bug，按已有日志request/job/session和相关测试定位，优先复用上述现成runner；仅在源码/环境变化或新失败时重新跑相应测试。没有新改动无需为“恢复”反复跑数分钟套件。

环境启动（按需，不自动停/重启用户服务）：
```powershell
Set-Location -LiteralPath "D:\SUMO Agent"
# 沿用本机已有.env，只核对变量是否配置，不打印其值。
.\.venv\Scripts\python.exe -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000
# 另一终端：
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```
Docker本机已存在 sumo-agent-mysql（mysql:8.4，交接核实时运行）；不删除或重建其数据。默认前后端监听在交接核实时未发现，需使用时再启动。开发可加 --reload --reload-dir backend，但改源码会中断正在运行的原任务，长任务期间用无reload入口；Windows子进程兼容逻辑仍保留。完整说明见启动命令.md。

恢复旧Codex会话的可选命令（新聊天恢复不依赖旧聊天）：
```powershell
Set-Location -LiteralPath "D:\SUMO Agent"
codex resume --last
```
从其它工作目录寻找旧会话可用 `codex resume --all`。真正全新聊天可直接粘贴：
> 请调用 $resume-work，读取项目根目录 AGENTS.md、AGENT_LEARNINGS.md、HANDOFF.md，核实当前分支与未提交修改。先向我说明已完成和待确认内容，保留工作区，不提交或推送，不自动实施尚未确认的车流容量分级方案。

## 8. 本次持久化审计

- 只创建项目本地三个文档；未修改全局AGENTS/全局学习文件/任何Skill；未启动新的子智能体。用户指令覆盖wrap-up默认的子智能体回顾和commit/push步骤。
- 根AGENTS.md之前不存在（0字符），目标不超过2000字符，写入后1436字符/3043字节。全局 C:\Users\HP\.codex\AGENTS.md 原为0字符且未改；D:\AGENTS.md不存在。本项目指令增长原因是首次建立长期规范，详细证据留学习台账而非堆到AGENTS。
- 未变更全局文件，故无全局变更SHA或备份；没有远程备份。三个交接文件将保持未跟踪/未暂存。
- 三份文档已重新读取，关键源码/测试证据路径存在，文档无行尾空白，Git空白检查通过；未检出私钥/密钥类字面值。原有225个Git可见文件逐个SHA-256比较全部一致，HEAD未变、暂存区仍空，新增仅三个交接文档（共64个按文件展开的未跟踪文件）。没有重跑业务套件，也没有把历史测试冒充交接阶段新测试。

