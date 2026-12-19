# SUMO Agent 开发交接

更新时间：2026-12-19（Asia/Shanghai）。工作目录 `D:\SUMO Agent`，原生Windows / PowerShell5.1。

## 当前目标、授权与完成状态

2026-12-19 LangChain 主 Agent 在原任务管理器中选择只读工具与澄清项，联合查询通过规划、执行、分析草稿、独立核验和按需补查完成。入口见 backend/plan/agent.py、tools.py、decisions.py 和 backend/task/flow/executor.py。保持服务端写入确认和会话资源隔离。未接入 LangGraph，未开发施工、排放、信控仿真业务。隔离 MySQL 全量 563 项通过，无跳过。最终核验顺序调整和新增案例另跑 12 项专项回归通过。tests/agent_live_smoke.py 使用真实模型 API 和合成数据，六类场景通过，写操作仅测至确认前。前端 31 项及构建通过。无新增依赖。

2026-12-18 14:15 资源栏按当前会话的直接输入编号跨标签归组。上传路网和源车流归入关联成果，无关联时折叠展示。仅调整前端，不迁移文件。前端 29 项、隔离 MySQL 相关回归 131 项、Vite 构建通过。Edge 验证 session_008 的同名源路网分别下载及简洁查看包内容。

2026-12-18 13:59 验证完成。隔离 MySQL 全量 545 项、前端 27 项均通过，无跳过。Vite 构建通过。Edge 在已有前后端只读检查 session_008 的路网和车流排序、生成方式、输入文件归组，并实际下载 inflows.csv 成功。

2026-12-18 会话和资源栏调整基于 main 的 e328307。删除会话后递增编号，保留 UUID、原目录和六个自然月的空闲超时。资源按完成或上传时间排序，区域模式和车流摘要在卡片上展示，辅助输入按会话和资源编号归组。历史路网输入迁移脚本已备份并补齐本机 11 份元数据，复查待处理 0 份。使用已有 5173/8000 实例只读查看。未授权提交。

2026-12-16 日志调整已完成。终端 LOG_LEVEL 默认 INFO，文件 LOG_FILE_LEVEL 默认 DEBUG，短 req/job 可检索 backend/log/app.log 的完整上下文。任务成功发布、质量待复核及背景异常分开记录。路径探测只增加日志，抽样算法和判定标准未变，等待用户讨论。隔离 MySQL 全量 401 项通过。最后过滤 HTTP 客户端常规请求后专项 38 项通过。复用已有 5174 和 8000，实测记录见 tests/results/flow_refactor/logging_report.md。未安装依赖或提交 Git。

用户已确认统一 Flow 重构。业务入口为 backend/flow_config/user_flows.yml，通用交互、确认和任务恢复分别在 backend/task/flow/interaction.py、confirmation.py、lifecycle.py。backend/service/resource_service.py 统一处理上传和侧栏绑定，backend/simulation/network_import.py 校验并登记本地路网。ChatPanel.vue 仅渲染当前交互控件，Workspace.vue 使用已完成任务通知恢复依赖。前端与后端需一起更新。尚未新增自动仿真和信号控制技能。本次重构未获提交或推送指令。

2026-12-16 已按最新要求统一所有产物任务。默认保存到 outputs/用户标识/session_编号_会话创建时间/output_任务时间/，指定时直接使用经校验的目录。路网修改与输入来源无关，原件不覆盖，上传快照和编辑清单分别保存在 workspace/uploads 和 workspace/manifests。确认时统一展示目录和改目录提示。输入路径由 backend/service/path_inputs.py 校验，普通文件默认限共享目录 workspace/inputs，可配置 LOCAL_INPUT_ROOTS。已登记文件校验用户和会话。每用户最多同时保留 100 个会话，展示编号递增，内部 UUID 隔离，删除会话保留文件。旧输出不迁移。

车道调整显式保留既有连接并检查转向与优先状态，限速和通行权限直接更新属性。已采用方案 C。backend/api/router/netedit.py、backend/infrastructure/sumo/netedit_view.py 和 NativeMap.vue 在本机 Windows 交互桌面上按窗口抓取 NetEdit 画面，网页同步缩放和平移。属性、叠加与图片导出使用原有网页视图。依赖 Pillow 13.0.0 已在 .venv 中安装并登记。预览按需启动和回收进程，不能关闭用户自己的 NetEdit 窗口。

2026-12-16 隔离 MySQL 全量 395/395，无跳过。前端 18/18 与生产构建通过。直接使用用户运行的 5174 与 8000 完成两组浏览器回归和原生画面对比，详见 tests/results/flow_refactor/native_report.md。未停止用户服务，未清理业务数据，未提交。前一轮交互回归见 tests/results/flow_refactor/natural_report.md，目录规则以本段最新说明为准。

上一轮统一 Flow 验证记录。隔离 MySQL 全量 376/376，无跳过，前端 18/18 与生产构建通过。真实模型联调通过 7 种车流的 14 个任务、8 类路网编辑、8 个路网与目录用例、2 个可视化场景及多会话浏览器测试。详见 tests/results/flow_refactor/report.md。额外验证包括不含 tests 目录运行、上传本地路网后查询、目录修改与重置、浏览器下载及中文日志双输出。测试仍由 Git 忽略。没有安装依赖，没有迁移或清理业务数据。

### 前一轮运行环境与验证记录

**重复服务已清理。** 已在业务任务/背景任务均为0后清理此前工具启动的后台后端15556/43412和前端20728，保留用户终端的后端20804（reload子进程会变）与前端44832。用户前端因原5173被占用自动使用5174，目前访问`http://127.0.0.1:5174`；配置仍默认5173，未来用户在自己终端重启前端后可回到5173。不要再次用工具启动正式服务。临时测试服务只用独立端口/库/日志，完成后回收。

统一目录说明在`backend/task/flow/output.py`；原`task/action/sumo/output_summary.py`已移除且没有兼容转发。Flow通过`supports_output_dir: true`声明能力，当时在确认摘要统一提供更改方式及确认/取消指令，本轮已将目录引导移至开场，bbox专属提示已删除。已覆盖22个入口、新会话、恢复任务、直接给全参数、更改目录重确认及新增配置Flow；还修复自定义目录不可用时的异常，保留参数并允许改目录重确认，不回退默认目录。

**前一轮验证为隔离MySQL 359/359、零失败/错误/跳过，324.513秒；前端16/16，构建通过。** 真实模型/MySQL/HTTP/原生SUMO共8个用例通过，包括3类默认目录改指定目录、真实路网默认目录、预期转换失败、3类无效目录改正恢复；实际检查6个指定目录及真实路网默认用户/Session/时间目录中的产物和manifest。Edge验证开场/确认引导可见，页面脚本错误0；下载成功/失败原因同时存在于独立stdout及文件日志。证据`tests/results/output_guidance/{report.md,backend_suite_final.log,live_result.json,frontend.log,build.log}`，截图在live_result.directory的`directory_intro.png`、`directory_confirmation.png`。临时8103/5177已回收；正式后端健康ok、前端5174 HTTP200。下面352项等是上一轮证据，不覆盖本轮新结果。

产品是基于E_Agent多轮澄清/记忆/任务挂起恢复的自然语言SUMO平台。本轮用户四项修改已实施：随机车流实测标定、仅真实来源背景、清理无用代码和tests输出、全链user_id并移除旧兼容。用户随后授权合并第3次提交到main，并授权验证后停本项目服务、备份迁移现有数据再恢复；两项已实际完成。

**截图话术、所有产物任务的输出目录摘要、真实路网背景与地名范围、大范围下载及终端/文件日志已完成修复和验证。用户已授权本批修复以“第4次提交 项目代码修复”提交、推送，并合并推送main；提交和远端状态以Git核验为准。** 后续用户要求提交并推送时，需一并合并推送main。不要把旧文档里的“容量标定仅讨论”或“有意保留sender_id兼容”恢复成当前规则。

用户已纠正名称为 `real_network_<时间后缀>`，不改成 real_work。五地实际外网下载、NET/POLY转换与共同加载全部通过；道路数/背景要素数分别为天安门475/2352、大学城1970/5010、禅城29805/14380、宝安64820/57705、天河24248/17179。前三地实际OSM又用最终无缓存实现重放原生转换验证。原始证据`tests/results/latest/place_repair_live.json`、`place_repair_native.json`；完整说明`network_repair_report.md`。**最终隔离MySQL回归352/352、零失败/错误/跳过**，206.487秒，证据`network_repair_suite_final.log`；前端16/16、构建通过；真实模型/独立8103/隔离MySQL的5个HTTP完整任务及stdout/文件双日志断言通过，证据`network_repair_api.json`。旧350项结果仅是上轮基线。

背景缓存/第二次背景HTTP下载已按最新要求删除；复用完整OSM，NET校验后用相同OSM转POLY，真实任务等待本地背景转换，失败保留道路并明确提示。编辑版本仍可异步继承背景。真实预算默认900秒；地图超50000节点自动分块并按ID合并，最多2个并发请求，未缩小用户确认范围。地标建筑向外扩800米并在确认前披露；行政区/显式bbox不任意扩张。使用参考项目原样查询仍复现上游502/数据库错误，详见`reference_query_probe.json`。未声称完成佛山/深圳全市验证或任意OD可达。

累计关键修改：`infrastructure/sumo/{real_network,osm_map,background}.py`、`infrastructure/logging.py`、`skill_runtime/{runtime,models,traffic_models}.py`、`simulation/{worker,jobs,output_paths,network_operations,resources}.py`、`task/action/sumo/{generate_real_network,network_operations,traffic}.py`、`task/flow/{output,flows,loader,validation,executor,operations_policy,visualization}.py`、`flow_config/{system_flows,user_flows}.yml`及`api/app.py`、`config/config.py`。新模块osm_map.py、traffic_calibration.py、task/flow/output.py和两份迁移脚本均属于本批提交内容。

## 当前架构与已交付能力

Vue3/Vite → FastAPI(user_id/session_id) → DialogueService/MySQL → DialogueEngine/严格TurnPlanner → Flow/Action → NetworkJobManager/Worker → 显式SkillRuntime/12个Skill → SUMO/OSM → 受控产物与资源界面。

- 六种真实区域入口、双向简化网格及边界延伸、名称查询、八种编辑、计划预览/实际差异/PNG、七种车流、自动背景、双输出日志均保留。
- 多轮澄清、完整参数跳过重复收集、服务端用户确认、会话隔离、任务挂起/恢复、严格超过6个自然月的滑动空闲超时保留。job和network对象选择都核验当前Session。
- API/领域/JSON/ORM真实列统一user_id；SHA256 owner_id仍用于隔离。后台提交必须明确Session。输出默认用户/Session/新时间三级目录；自定义路径仍受绑定/归属/版本/不覆盖约束。
- 删除旧place_radius/include_background参数迁移、手动背景API/Job、旧目录及无Session资源回退、旧NET重新转换名称、无用演示与休眠onboarding；保留当前collect_upload分派和coordinate_radius。
- 仅真实路网及真实来源衍生编辑准备背景，简化来源不下载。真实任务同步等待本地背景转换，不使用背景缓存或独立背景下载；背景失败保留道路并明确提示。编辑背景的父子协调和原子发布保留。

## 随机车流当前实现

关键位置：

- `backend/infrastructure/sumo/traffic_calibration.py`：原生指标、有效低负载参照、有效车道公里、递增与区间细化试跑、流量与行驶总里程曲线峰值、分级选择、版本缓存。
- `traffic_methods.py::random_demand`：严格边界池、仅泊松发车、先路由后测量、完整时段验证、最多3次反馈调整。
- `traffic_common.py::route_and_validate`：保持实际测量车辆的发布签名、数量/权限/连续连接/全路线加载；不再按Edge数推算流率。
- `simulation/resources.py::public_metadata`：幂等公开目标/实测等级与数值指标；`worker.py`区分未达目标与合法零需求；`ResourceCard.vue`实际显示结果。
- `config/config.py`、`SkillRuntime.__init__`、`api/app.py`：TRAFFIC_*默认900秒/轮、7轮、标定墙钟90秒、单次实际试跑90秒、车辆预算100000，总Skill默认240秒。缓存workspace/cache/traffic。

默认路网＋轻/中/重、1小时、passenger、seed42、泊松。随机车流显式数量按期望值折算小时发车率；显式流率不篡改。合法零样本不补车。没有有效运行观测不能宣称轻达标；入口积压不能单独证明重。未达到目标如实显示；缓存命中仍核验本次实际发布车辆。

本轮重要修复证据：SUMO内部毫秒精度会改变路由后时刻，原“先测再路由”已改；无观测误报light、缓存缺baseline仍命中、实际泊松超预算、公开指标二次投影丢失、跨Session选job均有回归覆盖。容量是有限窗口网络试跑估计，不能当作任意城市的固定系数或每车道物理容量。

## 上一轮基线与保留证据（当前结果见顶部）

所有命令在项目根，使用已有.venv，未安装依赖：

| 验证 | 命令/结果 | 保留证据 |
|---|---|---|
| 修改前基线 | 原隔离套件312/312 | tests/results/latest/baseline.log |
| 最终完整MySQL/原生SUMO | `.venv/Scripts/python.exe -B tests/run_isolated_mysql_suite.py`；**350/350，失败0、错误0、跳过0**，255.474秒 | latest/backend_suite.log、mysql_suite.json；库sumo_agent_test_network_v2_a1e7e29669c1 |
| 前端 | `node --test tests/frontend_upload_regression.mjs`；**16/16** | latest/frontend.log |
| 构建 | `npm --prefix frontend run build`；通过 | latest/build.log |
| 完整1小时负载 | `tests/run_calibration_validation.py`；网格和真实下载OSM路网各轻/中/重均达目标 | tests/results/final_grid/result.json、final_real/result.json及各manifest/原生指标 |
| 真实模型七车流 | `run_operations_isolated.py --traffic`；缺参/完整输入共14个SUCCESS、7次下载、浏览器错误空 | latest/traffic_result.json |
| 真实模型八编辑 | `run_operations_isolated.py`；八类全部passed | latest/edits_result.json |
| 真实/简化可视化 | `run_operations_isolated.py --visualization`；两例passed，预览/过期确认拒绝/实际差异/图片导出通过 | latest/visualization_result.json |
| 小范围外网背景 | `run_background_live.py`；13条道路、140要素，二次cache hit且字节一致 | latest/background_live_result.json及报告中的当前目录 |
| 正式源码独立 | 完整套件内复制无tests源码，加载12个Skill并实际网格/查询/编辑/可视化/车流/启动 | test_runtime_independence.py与完整套件 |

实际网格重载：计划4794、进入683、完成425、待发车4111，测量窗平均速度0，平均排队总长约1887米；真实OSM重载：计划1957、进入1694、完成1633、待发车263，平均速度约5.25m/s、排队总长约312米。具体数据是这两张路网的实测结果，不外推任意城市。

保留57个test_*.py模块及当前runner/夹具。删除39个过时脚本、328个根历史输出、274个嵌套旧输出，并逐个删除54个空目录；tests根现在只有fixtures/results两个子目录。工具拦截过组合命令，最终使用逐文件校验和仅删空目录完成，未删业务产物或参考代码。详见tests/README.md、latest/cleanup.json。测试及结果仍被.gitignore忽略，不擅自force-add。

## 现有业务数据已迁移并恢复服务

按用户明确授权，在350项回归和联调通过后执行；停服前确认PENDING/RUNNING Job为0：

1. `scripts/migrate_user_identity.py --apply --output-root outputs --output-root workspace`：真实列重命名，116条状态及相应schema身份位置转换；资源与manifest身份按归属校验。
2. `scripts/migrate_resources.py --apply`：31资源转换、30旧目录复制、27状态加入归档或去旧标记，保留当前任务和原文件；合法custombinding原位保留。
3. 两工具再次preview均0待改；保留原始快照：
   - `workspace/migration-backups/identity_20261215_063930_4218ee4e5f5548f0b82e79c6c5b3d025.json`
   - `workspace/migration-backups/resources_20261215_064000_52daf057da0a4e359a8fbed0085107d9.json`
4. 独立对照原快照：116原始对话当前任务/挂起/焦点/历史逐项一致，31资源ID一致，29对原始与发布产物字节一致。17个成功资源在16个用户/Session组合中均可通过当前API列出，2次真实HTTP下载一致。证据latest/migration_verification.json、restored_api_verification.json。

前后端已恢复：`http://127.0.0.1:8000/health` status=ok/database=true/netconvert=true，前端5173返回200。原有--reload设置保留；使用可跟踪exec进程会话启动，当前会话号backend1097、frontend5327（仅本轮工具引用，未来恢复不要依赖这些编号）。不要结束或重复启动它们。业务库、原文件和备份不可清理。

## Git与后续

- 本批修复以 **0fb640fc88beb8993f38cae9692b291245761fbd**（第3次提交）为基线。
- 开发分支 **feature/traffic-calibration-cleanup**；用户已授权提交描述“第4次提交 项目代码修复”，推送开发分支并同步main。通过git log、工作区状态及远端ref核验实际完成状态。
- 测试及输出、参考代码、运行数据和本地凭据继续遵循原忽略规则，不擅自force-add。不擅自清工作区、重置、回滚业务迁移或停止服务。
- 未交付：生产鉴权/多worker分布式、任意城市下载成功率、检测器完整仿真拟合、GPS实测准确率、新输入格式（VISUM/无时间trace/自定义vType）。不要把加载通过当作这些验证。
- 新窗口先读AGENTS/HANDOFF/AGENT_LEARNINGS，以源码与当前Git/进程核实。当前无已授权未完成业务项，等待用户新任务。
