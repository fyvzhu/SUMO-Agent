# 已验证的项目经验与决策

历史测试以日期和版本为界。迁移、停服务和发布授权仅限当次操作。最新开发状态与验证范围见 HANDOFF.md。

## 身份、Session 和任务生命周期

- HTTP、领域模型、JSON、实际 MySQL 列统一 `user_id`，不使用 sender_id 别名、同名属性或旧列映射。`owner_id` 的 SHA256归属摘要不是旧兼容，须保持算法与大小写隔离。
- Session 独立保存任务、挂起栈、焦点、历史及资源。后台提交必须显式传有效 session_id；输出只接受用户/Session/时间三级目录或受控自定义绑定。不在新会话恢复旧无Session资源。
- TTL 严格为空闲超过6个自然月。按服务器本地时间计算，到期月份没有对应日期时取月末同一时刻。新输入滑动续期，读取历史、切换和轮询不续期。过期清上下文并创建新Session，保留历史；显式Session请求和上传同样执行。
- 恢复逻辑见 `backend/task/flow/lifecycle.py` 的 restore、on_resume 和 resume_on_request。需用户明确恢复的任务不能在无关查询结束后弹出。恢复后重新核验确认。job 和 network 对象选择都传当前 Session。
- 历史回归涉及 test_session_api、test_session_idle_timeout、test_interrupt_resume_scenarios、test_traffic_flow、test_required_session。修改规划器后需重验。

## 交互与资源绑定

- 每个任务实例保留自己的资源、交互和确认快照。同类任务可以独立挂起，恢复时按实例选择并重新核对。历史只展示，只有与当前交互编号匹配的控件可用。重放请求要读取实际响应所属的会话，尤其是空闲超时后创建的新会话。
- Flow 声明资源角色，上传、侧栏发送都在 resource_service 校验和绑定。上传路网需通过 XML、结构和 SUMO 加载校验。对比路网不能与源路网相同。车流文件按内容识别用途，歧义或重复需用户重新选择，不能按上传顺序猜。
- 后台任务的完成事件通过 /api/chat/resume-job 处理。仅匹配当前会话正在等待的任务，重复通知无效，不新增用户轮次、不刷新 TTL。变更参数、来源或目录后重新核对。轮询、历史、下载和预览均应带 session_id。
- 规划时只公开声明过的可写参数和必要的任务信息。无活动任务的 set_slots 单独返回应触发结构化重试，不能自动代选任务。切换任务再次提取时必须核对目标。

## 规划与确认

- Prompt 保留规则、Task 结构、Chitchat 结构。只有 task/chitchat 两轨。模型分阶段选 Skill、操作、提交参数，服务端构造 TurnPlan。不能在选择阶段提前公开全量命令及参数。
- `_structured` 使用严格 function_calling，每阶段要求一次有效工具调用，默认最多两次尝试。与 `plan_turn` 的参数反馈重试分开。不能靠堆提示词、放宽结构或拍平错误 JSON 修补。
- 完整参数直接进入执行或确认，缺项逐步收集。生成和修改只能由服务端核验下一轮用户明确确认；恢复任务、更新参数或换源版本都不能自动代签。

## Skill、上传、输出与路网

- 使用 SKILL.md frontmatter + scripts/references/assets 和显式 SkillRegistry。决策目录与可执行注册表职责不同，可视化等内部能力不必作为独立业务选项。禁止从 Markdown 执行任意代码，不恢复 skill.yaml。正式实现不导入 tests。
- 上传按用户/Session/Task/角色/摘要绑定，只在具体收集消息下显示“上传相关文件”。服务端解析资源ID与路径，UUID按明确用户JSON原样保留，不猜近似ID。
- 生成路网、修改路网和生成车流均默认使用当前会话的新时间目录，上传文件、发送资源或输入路径均遵循相同规则。确认消息显示输出位置。可在确认前直接回复文件夹路径（例如 D:\SUMO），或回复“使用默认目录”。改目录后需要重新确认。只读查询不分配输出目录。
- 每位用户最多同时保留 100 个会话。显示编号至少三位，使用会话状态中的 `last_session_number` 递增，删除不回收。首次读取缺少计数器的旧状态时，核对该用户存量会话与默认输出目录中的最大编号，在下次正常保存时持久化。既有会话、UUID 和目录保持不变。
- 会话按最后交互时间排序，资源按任务完成时间或上传时间排序。真实路网显示 `area_mode`。使用当前会话的 `upload_id` 或 `inputs` 中的角色与编号匹配资源，禁止按文件名或顺序附会。历史范围文件只能由 `scripts/migrate_region_inputs.py` 核对用户、上传轮次和原件摘要后补齐归属。
- Windows 本机默认打开 NetEdit 实时预览。后台为当前会话创建独立预览进程，网页只显示路网视图区。修改前后可并排观察，滚轮或加减键缩放，拖动或方向键平移。点击“路口细节”可查看单条目标道路的终点路口。蓝色为选中的对象，底栏列出关联变化。预览只转发导航指令，关闭或停止请求约 35 秒后回收对应进程。需要查询属性、叠加连接或导出图片时选择“属性与叠加对比”。
- 自然语言路径在 `backend/service/path_inputs.py` 提取。已有资源先查当前会话；普通文件限制在 LOCAL_INPUT_ROOTS 或默认 workspace/inputs。路径与上传共用 register_files、校验、角色绑定。原始本地 NET 以校验过的副本执行，来源只由服务端记录。本地文件副本存入 workspace/uploads，独立于任务输出。
- 六种真实入口：bbox、place_area、coordinate_radius、polygon、od_extent、taz_extent。旧place_radius和用户include_background参数已删除。上传几何外包矩形不是精确裁剪；无应用面积/半径上限。
- 简化网格固定双向，仅nx×ny、道路长度、车道数；attach-length等于道路长度，保留延伸边界。不要新加“开放路网”参数。
- 保留中文道路名，Edge ID不改中文。歧义澄清，不把附近小段扩成整条路；删除旧NET重新转换名称的兼容链，保留当前生成/编辑的核验名称映射。
- 查询、八类编辑、预览和实际差异共用当前实现；修改新版本，确认绑定源SHA与计划指纹。最大弱连通核心不保证任意有向OD可达；网格和编辑不额外删道路。

## 背景与日志（按最新实测要求更新）

- 仅真实路网及其衍生编辑自动准备背景。简化及其衍生编辑不下载背景；编辑判断真实来源链，不能仅凭投影存在决定。手动补背景API和旧background Job类型已删除。
- 用户最新要求以 fyvzhu/sumo_agent 的同一OSM顺序转换为参考；已移除背景缓存、第二次背景HTTP下载及其配置。初次下载包含道路、建筑、水域等场景；真实路网任务等本地POLY转换/共同加载校验后完成，失败保留合格道路并明确提示，不能假报完整成功。编辑版本继续验证坐标框架后继承背景。
- 地标建筑边界不等于道路范围：天安门 city_gate 原bbox仅约155×42米，当前将建筑边界向外扩800米并在确认摘要说明；行政区/地点区域及显式bbox不任意扩张。广州大学城原失败可复现为OSM map超过50000节点；上游容量错误时拆分地图请求并按类型/ID合并，全块完成才发布，不缩小用户范围。下载同时最多2个请求，真实生成独立时限默认900秒，非真实任务仍用SKILL总时限。
- 区分旧版 pending 背景重启续作与当前同步等待。保留父子任务协调和 POLY 临时写入、fsync、原子发布，不留半文件、不覆盖冲突文件。
- Loguru stdout控制台＋backend/log/app.log，UTF-8、10MB/7天，保留pid/request/job/session、真实调用位置和异常栈，关闭locals diagnose，脱敏且重复配置不叠加sink。测试必须设独立LOG_DIR；Windows下多个进程共享业务日志会在轮转时产生WinError32。默认configure_logging也遵循LOG_DIR。
- 历史测试记录有五地外网下载/原生转换/共同加载通过，宝安 64820 道路/57705 背景要素、天河 24248/17179。早期报告 `tests/results/latest/network_repair_report.md` 仅供本地存在时查阅，不保证全市或当前外网可用。

## 随机车流实测标定

- 七种车流保留。random默认严格SUMO拓扑边界、passenger、seed42、0–3600秒、泊松发车。边界并非地理外轮廓；无可达入口/出口不回退全网随机。
- 已弃用 Edge 数×固定系数。`backend/infrastructure/sumo/traffic_calibration.py` 的 effective_lane_km、next_random_probe、random_calibration、select_attempt 结合有效车道公里、受限试跑和实际观测选择结果。有限时间内的估计不能当作物理容量。
- 低负载参照要有有效运行样本。入口积压本身不证明路内拥堵。真实网换种子可能跨过中度，未达标或无有效观测时不得宣称达标。
- 试跑时限、次数和车辆预算以 `backend/config/config.py`、SkillRuntime 和 `traffic_methods.py` 当前实现为准。不要把旧轮次和阈值当成通用参数。
- 缓存命中仍须核对版本、输入和观测依据，并核验本次实际输出。
- 必须先duarouter，再测量实际待发布车辆。SUMO内部为毫秒，默认输出还会舍入；先测连续时刻再路由会使指标和产物不一致。当前发布保持测量签名（ID/时刻/车型/车道/路线），验证权限、连接和全路线加载。
- 泊松短窗可合法0辆，保存并实际加载，不补假车。探测同时检查期望和实际样本预算，不能截断后冒充泊松。随机车流仅泊松，数量按期望值换算流率。指定起终点要求车辆总数或小时流率二选一，分别写入原生 flow 的 number 或 vehsPerHour，不使用负载标定。
- 报告区分计划/已进入/完成/运行/待发车/末步尚未释放；已发车与尚未发车延迟分开。排队为全网各车道队长之和的时间平均。公开metadata投影必须幂等，否则Worker保存后API二次投影会丢指标。
- 旧标定完整1小时：网格轻/中/重300/1680/4800 vph，真实OSM路网125/1000/2000 vph均达当时阈值。数值仅是两张测试路网的实测结果，不能复制为城市固定参数。
- detector路由拟合/加载不等于完整观测仿真拟合，GPS全点覆盖不等于实测准确率。保留真实时间窗、车型权限、同车道计数去重、方向与每点覆盖、前导零TAZ编号；VISUM原生矩阵、无时间trace、自定义vType上传未交付。

## 迁移、测试与Windows执行

- 2026-12-15 双后台导致日志出现在错误终端。核对进程树、监听端口和带关联编号的前端请求。reload 父子进程不能算两套后台，端口存在也不能证明命中了正确实例。
- 正式服务由用户终端维护，Vite 可能从 5173 切到 5174。临时测试使用独立端口/库/日志并 finally 回收，不共享业务日志。
- 2026-12-15 历史验证含隔离 MySQL 359/359、前端 16/16、构建及真实模型 HTTP 8 用例，见本地 `tests/results/output_guidance/report.md`（若仍在）。

- 显式 scripts/migrate_user_identity.py → migrate_resources.py；默认preview，--apply先快照、预检归属/受控路径，再转换。只改schema定义位置，不递归改用户字典。MySQL DDL隐式提交，不声称整个迁移可由一个事务回滚。
- 2026-12-15已按用户授权停本项目服务执行迁移：116条对话保留，31资源ID保留，30目录复制，原文件保留。旧资源进独立归档，当前任务/历史/焦点逐项比较未变，29对产物字节一致；后端健康ok、前端200，17成功资源在16个用户/Session组合下可列出，2次真实HTTP下载一致。再次preview均0待改。
- 快照在workspace/migration-backups，不能删除或上传。后续迁移/删数据/停服务仍需对应授权，不能把本轮停服授权扩大到任意操作。
- 完整回归用 `.venv/Scripts/python.exe tests/run_isolated_mysql_suite.py`，核实创建独立库，不回退业务库。历史结果不能证明重构后的功能。
- tests 已部分跟踪，包括 H–N 分析和测试代码。专项输出可能被忽略，用 `git ls-files` 与 `git check-ignore -v` 分别核对。不能靠 clone 恢复本地结果、上传件和迁移快照，勿擅自 force-add。
- 历史测试环境为Windows PowerShell5.1、.venv Python3.11.15、SUMO1.26.0、Loguru0.8.0、NumPy2.4.6；先核对本地 .venv。rtree缺失可回退暴力查询，不为警告安装。
- Windows reload仍需受控Proactor子进程桥，取消后回收进程。PowerShell重定向日志可能UTF-16，读取识别BOM；中文编辑优先apply_patch UTF-8。CRLF警告不等于空白错误，git diff --check使用cr-at-eol。
- 工具曾拦截组合服务恢复和递归删除命令；以可跟踪exec会话恢复服务，以逐文件校验和仅删空目录安全完成清理。不要反复尝试大范围递归删除，也不能结束前忘记恢复用户服务。
- 用户要求提交并推送时，一并合并推送 main。未请求时不自动提交。

## 2026-12-20 — 路网下载的分阶段披露与 X 验证

- Status: verified（已核查正式实现、报告和专项检查）。其他业务与独立泛化效果为 unverified。
- Scope: 通过 API 调用模型，无微调。当前仅验证网格及六种真实区域入口。
- Lesson: 选 Skill 时只给名称与简介。加载选中正文后再决定操作和参数，隔离不同操作的字段，防止新建路网时被无关的 source_file 干扰。一个 GeoJSON 可能表示普通边界或交通分区，文件可用性不能代替用途判断。换文件不等于改目标。
- Evidence: 早期 X 原型曾把 -300 米改成正数，单查提交值无法发现。正式版增加原文核对，300 米可换为 0.3 公里，1500 米可换为 1.5 公里，-300 米必须澄清。正式 X 最终记录 53/56，三例停在澄清。详见 HANDOFF.md。早期 H–N、原型 X、正式 X 口径不同。
- Applies when: 保留任务中明确的有效事实，纠错只改错误项。用户目标、必需参数、文件角色、权限及写入确认必须核实。辅助轮次标注或模拟用户还有预设回答不能单独证明业务失败。评分留在测试侧。
- Revalidate when: 调整模型、提示、Skill、Schema、路径绑定或测试模拟器时，分别检查决策、确认提交与实际产物。先固定基线再测未用于调试的新表述。
- Fallback or rollback: 纠错用尽仍缺参或有冲突时停止提交，反馈缺口。保留原件及对话证据。不要恢复全量 Schema、并行旧规划器或默认跨任务选文件。
- Related files and commands: `backend/plan/disclosure.py`、`tests/test_planner.py`、`tests/production_x.py`、`tests/production_x_report.py`。复查命令及缓存限制见 HANDOFF.md。
