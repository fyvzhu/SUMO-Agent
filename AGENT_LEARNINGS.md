# 已验证的项目经验与决策

这里保存长期证据与适用边界；当前分支、完整文件清单和待确认方案见 HANDOFF.md。来源为实际源码、当前可访问会话及本机落盘测试。早期助手逐轮消息和部分即时终端输出已不可逐字恢复，不据此推测未验证结果。历史完成报告是当时快照，涉及背景成功条件时以本文件和当前源码为准。

## 2026-12-15 — Session 隔离、身份兼容与任务生命周期
- Status: verified
- Scope: 本地单进程 FastAPI、MySQL JSON 对话状态、Vue 工作台。
- Lesson: HTTP/界面以 user_id 为规范；内部 DialogueState.sender_id、数据库字段、owner_key 哈希及旧请求 sender_id 别名有意保留。两个身份字段冲突须拒绝，不能直接改名导致历史所有权失效。
- Lesson: 新会话独立保存 active_task、paused_tasks、focused_object 和历史；删除会话删除该会话对话状态，不删除生成文件和 Job。Session 切换/历史读取不续期；正常新输入续期。
- Lesson: TTL 是严格“空闲 >3600秒”，不是任务创建后固定倒计时。过期清理运行上下文和挂起任务，保留旧历史，创建新 Session 并让前端接收有效 session_id；上传及显式 Session 请求也必须执行此规则。
- Lesson: 新 Flow 挂起完整原 TaskContext；当前 Flow 结束后项目会自动恢复挂起状态，运行 on_resume 并引导补参/再次确认，不自动代替用户授权写操作。这是当前实现，不应根据原 E_Agent 截图猜测当前行为。
- Evidence: tests/test_sessions.py、test_session_api.py、test_session_idle_timeout.py、test_interrupt_resume_scenarios.py、test_traffic_flow.py；最后完整312项回归全部通过。前三种独立挂起场景及车流相关三组场景有覆盖。
- Applies when: 改会话管理、记忆、对象引用、任务切换、上传或请求重放。
- Revalidate when: 状态序列化、会话 API、TTL、流程推进器改变；增加多进程部署时需重新设计锁与 Worker。
- Fallback or rollback: 保留兼容字段和历史，先修正隔离与确认逻辑；不清空业务数据库解决状态问题。
- Related files and commands: backend/domain/state.py (Session/DialogueState)、engine/dialogue_engine.py::_prepare_session、service/dialogue_service.py、task/command/processor.py、task/flow/executor.py、api/identity.py；主验证命令见 HANDOFF.md。

## 2026-12-15 — 意图路由与“嵌套错误”的正确处理层
- Status: verified
- Scope: LangChain 结构化工具调用和项目 TurnPlan。
- Lesson: 提示词保留“任务说明/规则/Task结构/Chitchat结构”，当前只有 task、chitchat 两轨。对模型暴露的是扁平 routes + commands 工具参数，由服务端转换成内部 TurnPlan；不要求模型直接拼装 task/chitchat 嵌套 JSON。
- Lesson: TurnPlanner 用 with_structured_output(..., method='function_calling', strict=True, include_raw=True)，验证恰好一次工具调用、完整类型和允许命令；结构无效仅重新询问一次，再失败则不执行。完整参数可直接进入相应执行/确认阶段；缺参数仍应启动正确业务再 collect。
- Lesson: 单纯把 prompt 压缩至极短、堆叠大量领域规则、接收额外嵌套字段或在本地盲目“拍平修复”，不能代替服务端输出契约。严格校验保证无效计划不执行，不保证任何模型永远不会产生无效输出。
- Evidence: backend/plan/planner.py、schema.py、turn_plan.py；backend/prompts/jinja2/turn_plan.jinja2；结构化计划和真实模型联调证据包含于312项回归及 tests/visualization_live_result.json。
- Applies when: 新增 Flow、变更模型/provider、排查“没识别出意图”和“格式无效”。
- Revalidate when: LangChain/provider/tool-calling 协议或槽位 schema 改变。
- Fallback or rollback: 保留诊断并拒绝执行，不把解析失败算作已完成业务，也不伪造未知 Flow。
- Related files and commands: backend/plan/；backend/infrastructure/llm.py；backend/flow_config/user_flows.yml；通用流程和领域策略分离。

## 2026-12-15 — Skill、文件归属和输出目录契约
- Status: verified
- Scope: 当前12个注册 Skill、上传资源、默认与自定义输出目录。
- Lesson: Skill 使用 SKILL.md YAML frontmatter，正文加 scripts/references/assets；没有独立 skill.yaml。SkillRegistry 显式注册允许的执行器，loader 校验 name/version、文件大小及路径；Markdown 本身不执行代码。
- Lesson: 默认目录是 outputs/<清洗user_id>__<owner哈希前12位>/<session_id>/output_年月日_时分秒_微秒/。OSM/NET/POLY 名带相同时间后缀，前端优先显示实际文件名；内部 UUID 仍作资源主键。
- Lesson: 用户明确指定目录时 OutputStore.allocate_custom/resolve 使用 outputs/.bindings 的归属绑定和唯一 manifest_<时间>.json，既不强制再建 output 子目录，也不放开任意客户端路径执行。禁止覆盖已有产物。
- Lesson: 上传按钮只在具体参数/文件收集消息下出现，绑定当前 task/session/角色。文件与右侧资源 ID 都经归属、Session、摘要、源 NET SHA 校验；可信服务端才提供 source_file/input_files。明确 JSON 中的资源 ID 按数据保留，不让模型抄写 UUID 时漏字符，也不猜近似 ID。
- Evidence: test_output_layout.py、test_upload*.py、test_query_resource_identity.py、test_traffic_inputs.py、test_runtime_independence.py；完整312项通过。
- Applies when: 新 Skill、上传、资源发送、下载接口、输出结构或文件命名改变。
- Revalidate when: 改部署文件系统、增加共享存储/多用户鉴权、改变 loader 或 OutputStore。
- Fallback or rollback: 保留老目录受控解析和归属绑定；拒绝越界路径/不完整输入；不靠只修改 allocate 来绕过 resolve。
- Related files and commands: backend/skill_runtime/{loader,registry,runtime,output}.py；backend/simulation/{output_paths,resources}.py；backend/uploads/；tests/test_runtime_independence.py 验证复制出的无 tests 正式源码仍可运行。

## 2026-12-15 — 道路名称、查询编辑与范围语义
- Status: verified
- Scope: 真实/简化 NET；查询、八种编辑及只读可视化。
- Lesson: SUMO Edge ID 与中文道路名是不同属性。转换保留 --output.street-names，network_names.py 通过确定性映射保留/补充名称；模型只提取需求，Python 解析真实候选。名称歧义/地点解析失败时必须澄清或拒绝，不能把“附近一段”扩为整条道路。
- Lesson: 查询支持摘要、道路搜索/详情、交叉口、车道、连接、比较、校验和可视化；编辑支持 set_speed/delete_edges/set_lane_count/set_permissions/set_oneway/set_connections/crop/add_edge。编辑新版本，原 NET 不变，目标预览绑定会话/Task/计划指纹/源 SHA。
- Lesson: 六种真实路网入口是 bbox、place_area、coordinate_radius、polygon、od_extent、taz_extent；place_radius 仅兼容旧任务。多边形/OD/TAZ 当前解析为外包矩形获取数据，不等于精确边界裁剪。无应用人为面积上限，但远端额度、时间和内存仍有限。
- Lesson: 简化路网只收集 nx×ny、道路长度、车道数，固定双向；netgenerate --grid.attach-length 与 road_length_m 一致，保留延伸边界。不能在 UI 添加“开放的简化路网”新参数或额外话术。
- Lesson: shared condition_network 包含连接修复、最大连通核心和加载/连通性/路径校验；真实生成按当前策略取核心，网格保持 nx×ny 原生成道路。自动校验不保证任意 OD 都可达。
- Evidence: test_network_edit.py、test_network_processing.py、test_all_area_modes_execution.py、test_network_visualization_background.py、test_visualization_api.py；真实/简化浏览器案例均 SUCCESS、错误列表为空。
- Applies when: 名称匹配、裁剪、路网修复、编辑预览、NET 导入与路由。
- Revalidate when: 更换 SUMO/netconvert 版本、修改坐标/名称转换和道路选择规则。
- Fallback or rollback: 不猜目标；保留不可变源版本与完整后台诊断，不以弱化校验消除提示。
- Related files and commands: backend/infrastructure/sumo/{real_network,simplified_network,network_names,network_query,network_edit,network_processing,network_visualization}.py；backend/task/action/sumo/network_operations.py。

## 2026-12-15 — 背景的最新独立执行决策及缓存证据
- Status: verified
- Scope: OSM 数据、polyconvert、SUMO，当前本地单进程 Worker。
- Lesson: 已否决“背景是用户可选参数”和“背景失败必须导致道路失败”。最新规则是默认自动准备，但道路通过校验即可发布；后台独立准备背景，无前端处理状态/重试提示。背景是 OSM 建筑/绿地/水域图形，不是卫星影像。
- Lesson: 道路 runtime 和后台预算分离；默认背景120秒、单HTTP20秒、最多两轮，后台并发1，缓存TTL86400秒。缺 polyconvert/sumo/typemap 在 HTTP 前发现；临时网络/限流按分类重试，永久HTTP错误不在同端点盲目重试。无场景要素可生成合法空图层，不造假图形。
- Lesson: 缓存 OSM 来源及经过 SUMO 共同加载的 POLY。图层key绑定 OSM/NET 内容、工具版本/路径和typemap，读缓存验摘要、TTL，图层仍实际加载校验；损坏/过期/源变化重建。完整 OSM map 数据可复用；道路专用 Overpass 结果偶然带场景标签不证明区域场景完整，必须按查询覆盖契约补充获取。
- Lesson: Worker 成功道路上的 _background pending 检查点在重启后续作；关闭取消后台任务，不更改道路 SUCCESS。父背景尚未完成时编辑可先成功，子背景等待父层再校验继承，等待应在背景信号量外且 shield 父任务。预检查兄弟进程异常时必须取消并 await 其它进程。正式 POLY 先写临时文件/fsync，再原子硬链接发布，不留下半文件或覆盖冲突文件。
- Evidence: test_background_resilience.py 的14项测试包含缓存损坏/失效、源缓存复用、工具缺失、403/429/503分类、独立超时、父子竞态、失败进程回收、原子发布/重启；test_logging_files.py 两项；已并入312项完整回归。RED→GREEN见 tests/background_review_mysql_red.log 与 background_review_mysql_green.log。
- Evidence: tests/background_live_result.json：真实OSM小范围、13条Edge、140个背景要素，第二次缓存hit且字节一致；这是成功性/复用证据，未测量整城成功率或缓存加速倍数。
- Applies when: 背景下载/转换、NET 编辑继承、Worker 取消/启动、文件发布。
- Revalidate when: SUMO/OS、缓存key/TTL、投影、文件系统硬链接支持、并发模型改变。
- Fallback or rollback: 保留合格道路并记录 background failed；外部服务不可用不能承诺100%背景成功；不要恢复“背景失败阻断道路”的旧规则。
- Related files and commands: backend/infrastructure/sumo/background.py::{preflight,generate_background,prepare_result_background,inherit_background}；simulation/worker.py::{_publish_layer,_schedule_background,_prepare_background,start,close}；config/config.py BACKGROUND_*；现有旧报告的必需成功条件已被本条替代。

## 2026-12-15 — Loguru 双输出与调用位置
- Status: verified
- Scope: 本项目 Python logging、ASGI 和业务日志。
- Lesson: 单终端sink不足以回溯失败；当前控制台＋backend/log/app.log，UTF-8，默认10MB轮转、7天保留。配置初始化早于 lifespan；打印启动、数据库就绪、阶段、成功/失败及真实原因。
- Lesson: request_id/job_id/session_id 通过上下文关联；InterceptHandler 用正确深度保留原始调用位置，不能让所有标准日志都指向 logging.py:emit。异常栈保留但关闭 locals diagnose，消息和异常都脱敏；重复配置不叠加sink。
- Evidence: tests/test_logging_files.py（双输出、中文、上下文、真实调用位置、轮转、异常脱敏、重复初始化）和 test_log_context.py；浏览器联调 backend 日志也记录了成功状态。
- Applies when: 新增长链路操作、原生日志桥接和错误处理。
- Revalidate when: 改Loguru版本、日志format/filter、ASGI多进程或输出目录。
- Fallback or rollback: 保持可追踪的明确成功/失败信息；不记录 .env、模型密钥、用户认证信息或整个原始请求。
- Related files and commands: backend/infrastructure/logging.py::{configure_logging,InterceptHandler,redact}；backend/api/app.py；参考已阅读的公开项目 https://github.com/fyvzhu/traffic_regulations_rag/blob/main/backend/log/log.py 。

## 2026-12-15 — 七种车流已交付范围与随机分级局限
- Status: verified
- Scope: traffic_generation Flow、七个 traffic-*-generation-skill。
- Lesson: 已实现 random/od_pair/geo_od/taz_od/turn_ratio/detector/gps；源版本、文件角色/单位/时段、车型权限、严格路由与必要加载校验均需保留。加载通过不代表整时域仿真、真实拥堵、观测拟合精度或GPS匹配准确率已证明。
- Lesson: 当前随机方法严格边界候选（--fringe-factor max + --allow-fringe）；默认 passenger、seed42、0–3600秒、泊松出发。轻/中/重期望小时数仍为允许普通Edge数×0.2/0.8/1.5。heavy是需求标签，不能保证拥堵；这套分级尚未被容量标定方案替换。
- Lesson: 泊松按 expovariate(rate/3600) 抽样，短时间/低均值可合法零车，P(N=0)=exp(-均值)。合法零需求应保存并实际加载，绕过不接受空输入的路由阶段并如实通知；不为凑数补车。明确总数则固定N、随机安排时刻，不再称总数是泊松。
- Lesson: detector routeSampler 按真实观测窗拟合、不把600–1800平移成0；同车道同窗多个传感器不可重复求和。DFrouter原生时间为分钟、PKW/LKW保留乘用/货车实际权限。GPS须验证所有点，等距双向以整段轨迹判别，不能默默丢弃离网点。
- Evidence: tests/traffic_live_final_result.json 七方法全部passed、各完成缺参与完整路径共14个SUCCESS；tests/COMPLETION_TRAFFIC_BACKGROUND_2026-12-14.md、test_traffic_skills.py、test_traffic_advanced.py、test_traffic_flow.py；当前312项全套回归包含这些测试。
- Applies when: 改需求方法、输入格式、时间/车辆单位或需求等级。
- Revalidate when: 改随机强度策略、边界定义、原生SUMO脚本或新增文件格式。
- Fallback or rollback: 拒绝无法覆盖/不可达/单位不明的数据；无候选边界不回退全网随机。容量标定仅是待确认方案，不能宣称已实现。
- Related files and commands: backend/infrastructure/sumo/traffic_{generation,common,methods,detector,io,zones,preflight}.py；skill_runtime/traffic_models.py；task/flow/traffic_policy.py；simulation/traffic_operations.py；教程第13节。

## 2026-12-15 — 环境、依赖及测试隔离
- Status: verified
- Scope: 本机 D:\SUMO Agent、原生Windows PowerShell5.1、项目.venv Python3.11.15、SUMO1.26.0。
- Lesson: Windows --reload 可能使用 Selector loop，原生异步子进程不受支持的问题发生在下载前，增加HTTP重试无效。process_runner.run_process 在受控 Proactor 线程执行并在取消后等待子进程回收；不能取消后遗留进程。
- Lesson: PowerShell5.1 默认重定向日志可能UTF-16、终端显示换行不代表源文件被破坏；读取检测BOM或用Get-Content自动识别。不要把多行中文Python通过PowerShell管道传输来编辑文件；优先apply_patch UTF-8。Git CRLF警告和空白错误分开判断。
- Lesson: 安装依赖前检查项目解释器。既有Loguru0.8.0没有重装；routeSampler确实需要NumPy，确认缺少后安装numpy2.4.6并登记。requirements.txt维护运行依赖；new_requirements.txt含实际安装/历史说明，不应把历史aiosqlite测试包重新引入生产。rtree缺失时SUMO可退回暴力空间查询，未安装此可选加速。
- Lesson: 测试单向调用正式代码。run_isolated_mysql_suite.py只分配唯一 sumo_agent_test_* 新库，helpers拒绝未配置/非隔离库，不能回退业务库或清理未知已有行。完整测试必须报零跳过才可称全部验证。
- Evidence: tests/test_windows_process.py、test_runtime_independence.py、run_isolated_mysql_suite.py；最后312/312、零跳过；真实SUMO manifest记载1.26.0；本次wrap-up只读核实Python/Loguru/NumPy版本。
- Applies when: 环境恢复、联网/子进程诊断、安装依赖和执行回归。
- Revalidate when: Windows/PowerShell/Python/SUMO升级、虚拟环境迁移、测试分配器改变。
- Fallback or rollback: 使用项目.venv且单ASGI worker；先查日志与阶段再定位网络或转换，不重新安装已有依赖，不停用户服务。
- Related files and commands: backend/infrastructure/sumo/process_runner.py、requirements.txt、new_requirements.txt、启动命令.md；测试报告由HANDOFF索引。

## 2026-12-15 — UI约定、证据边界及仅本地交接
- Status: verified
- Scope: 用户明确要求的产品行为与开发交付。
- Lesson: 左会话栏负责新建/切换/删除，中间聊天，右侧仿真资源；标题为“SUMO 智能交通仿真平台”，Agent标识右对齐；紧凑字体/间距，用户用frontend_materials/用户.png，不显示“你”或Turn。路网类型只给真实/简化两项；真实模式先选再收具体参数。文案用“请稍等”，成功为“路网已生成，已通过必要校验，可在右侧‘仿真资源栏’中查看和下载。”（源码使用中文双引号）。
- Lesson: 失败资源不进入右侧成功列表，详细诊断留后台；不要用任务记录或背景成功/失败说明挤占界面。已有背景的显示切换/文件下载仍保留。
- Lesson: tests、参考代码、workspace、outputs及日志被.gitignore忽略；本机新会话能读取，单独clone提交树不能获得它们。必须在受版本控制的交接文件里保存关键结果、命令及范围，不能只写“看忽略日志”。未来是否发布测试须由用户决定，不可擅自force-add。
- Evidence: 当前Vue组件、.gitignore；前端15/15、生产构建及真实/简化两例浏览器通过。最新背景外网测试仅小bbox；此前受控OSM车流联调不能证明四个整城都可下载。
- Applies when: UI改造、对外说明、发布与交接。
- Revalidate when: 用户明确改变交互要求、背景定义或发布测试政策。
- Fallback or rollback: 事实分成已完成/已验证/未验证/待确认；本次用户禁止远程备份、提交、全局更改、子智能体，按用户指令仅本地保存并停止。
- Related files and commands: frontend/src/components/；md文档/教程.md；HANDOFF.md；tests/COMPLETION_BACKGROUND_LOGGING_2026-12-15.md。

