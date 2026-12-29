## SUMO Agent

面向本地单用户的对话式 SUMO 交通仿真应用。仓库根目录为 `SUMO Agent`，后端源码扁平放在 `backend/`，统一使用 Python 包名 `backend.*`；Vue 前端位于 `frontend/`，不再依赖电商服务。

当前支持真实路网和双向网格路网生成、路网查询与修改、车流生成与查询修改、文字与多附件联合发送、任务状态和取消、资源查看与下载。可在本机预览仿真、对比信号控制策略、查看分析报告和回放。

论文实验的运行方式、对照组和判分口径见 [实验说明](experiments/README.md)。新增用例请读 [用例编写指南](experiments/CASE_GUIDE.md)。

## 输入与执行链路

真实路网提供六种区域输入模式，最终坐标统一为 WGS84：

Agent 根据当前目标、附件和会话判断类型与范围。参数完整时直接校验，缺少信息时再澄清。文件可在提出需求前、同一条消息中或追问后提供。

| `area_mode` | 必需参数 | 示例 |
| --- | --- | --- |
| `place_area` | `location` | 城市、区县等名称，先解析并确认范围，不收半径 |
| `coordinate_radius` | `center_lon`, `center_lat`, `radius_km` | 经度 116.397、纬度 39.908、半径 1 km |
| `bbox` | `bbox=[west,south,east,north]` | `[116.39,39.90,116.41,39.92]` |
| `polygon` | 上传 Polygon/MultiPolygon GeoJSON | 点击输入框左侧的加号添加文件 |
| `od_extent` | 上传含 `O_lon,O_lat,D_lon,D_lat` 的 CSV | 全部起终点覆盖范围并增加缓冲 |
| `taz_extent` | 上传分区 GeoJSON 或完整 Shapefile ZIP | 使用文件内全部分区的联合外包矩形；ZIP 需含同名 shp/shx/dbf/prj |

真实路网下载后，系统尝试从同一份 OSM 提取完整的行政区边界。在同一行政层级至少有两个具备可达起终点的分区时，路网的“资源文件”会提供 TAZ XML、GeoJSON、Shapefile ZIP 和分区编号表。分区可能仅覆盖部分道路，具体范围见生成记录。缺少分区不影响路网和背景发布。简化路网不会触发这项处理。

模式参数互斥；半径必须大于 0，应用不设置下载面积或半径上限；不支持跨日期变更线或极点的范围。半径、多边形和交通分区等输入先解析为外包 bbox，不能宣称精确边界裁剪。上传文件限 10 MiB，GeoJSON 无 CRS 时默认 WGS84，显式 CRS 和 Shapefile 投影通过 pyproj 转换；无效、文件体积或复杂度超限的上传会明确拒绝，文件上传限制不代表下载区域限制。仅接受当前六种模式。

简化路网仅收集 `nx×ny` 路口节点数、`road_length_m` 相邻路口间距和 `lanes` 每方向车道数。固定双向，横纵间距相同，保留边界延伸道路。默认速度 13.89 m/s，使用 SUMO 原生 `traffic_light` 路口，无需选择是否启用信号灯。

可选参数：`vehicle_classes` 默认 `["passenger"]`，支持 `passenger/bus/truck/bicycle/pedestrian`；`tls_type` 为 `static`（默认）或 `actuated`；`include_pedestrians` 默认 `False`；`network_name` 可省略，指定时只允许字母、数字、下划线和连字符，并排除 Windows 保留设备名。

### 分析不同信号控制策略对交通拥堵的影响

在聊天中附上同一场景的 `.net.xml` 和 `.rou.xml`，车流引用公交站时一并附上站点 `.add.xml`。也可以先下载真实路网或生成简化路网，再用自己的 OD 等输入生成车流，继续使用该会话的成果。路网需要包含信号控制器。

先在项目根目录 `.env` 中配置 `MYLIGHT_BASE_URL` 和服务要求的 `MYLIGHT_API_KEY`。地址使用 HTTPS，或通过 SSH 隧道访问本机回环地址。仅信号对比依赖此服务。

使用 AutoDL 时，在根目录 `.env` 配置 SSH 自动转发。若希望后端通过 tmux 启动远程 MyLight，再启用 `MYLIGHT_AUTO_START=true` 并填写[远端项目与 SUMO 环境路径](docs/mylight-api.md#ssh-自动转发)。先在 AutoDL 开机，再按原方式启动本地单进程后端和前端。终端与 `backend/log/app.log` 中的“信号控制服务连接成功”表示算法目录已通过鉴权及校验。可运行 `python -m backend.mylight_service status` 查看服务状态。

MyLight 需要实现[远程评测接口](docs/mylight-api.md)，已有的训练和评测脚本不能直接作为 HTTP 服务。

> 使用刚生成的车流与配套路网，分析不同信号控制策略对交通拥堵的影响。比较 Fixed-Time 和 Unicorn，基准为 Fixed-Time，主指标为 ATT，仿真从 0 到 3600 秒，保存到默认目录。

可选算法以 MyLight 实时目录为准，可混选至少两种规则或强化学习算法。确认后上传本次路网、车流及必要的公交站文件。服务端按外部场景准备配置，每种算法仅运行一次，统一使用随机种子 42。MyLight HTTP 服务需要支持[单次评测接口](docs/mylight-api.md)。对话显示进度和最近的中文日志，可通过对话取消。

结果卡和报告展示 ATT、AWT（已到达车辆的平均行程和等待秒数）、AQL（辆/交叉口）、完成率（到达车辆数除以仿真秒数，辆/秒），并列出远程调用总耗时与分段耗时。默认按 ATT 升序排名，也可指定 AWT、AQL（越低越好）或完成率（越高越好）。主指标按未舍入值比较，支持并列。缺测不参与排名，有效策略不足两种或路网各控制器首套方案均无多个放行状态时，不给出最优策略。

信号实验由 Python 校验本次结果、计算相对基准变化和各指标最优策略、绘图和排版。Deep Agents 根据本次任务目标、场景统计、单次指标与耗时生成摘要、策略对比、指标权衡、耗时分析、局限和建议。模型选择本次实验的事实并撰写解释。程序根据未舍入的观测值确定排名、并列及变化方向，把策略、指标、数值和单位作为完整语句输出。等待评测包含仿真执行、排队和轮询，无法据此推断单独的排队时间。仅当 MyLight 返回相应数据时才统计速度、路口延误和行程损失时间。

聊天回复约 150 字，和报告导读共享同一份实验依据。报告正文按主题分点，并附指标对比表。Markdown 与 PDF 共用正文，实验目录中可查看 experiment.json、原始指标和排名 CSV、对比图及回放。Markdown 图片引用同目录的 PNG。报告按字段复核并去重。无法通过的字段最多单独重写一次，不重跑仿真。模型超时或仍有字段未通过时，结果卡会明确提示，保留已通过的内容、数据报告、图表和回放。

本地 SUMO GUI 使用种子 42 同次仿真的实际信号时序。排名仅反映该场景本次结果。输出包括场景副本、分算法原始指标与 CSV、本地回放配置、柱状图、汇总 CSV、PDF、Markdown 和 `experiment.json`。移动时保留文件相对位置，查看已完成的结果无需服务器在线。

### Agent 怎样决定下一步

从[对话入口](backend/agent/dialogue.py)进入[模型上下文构建](backend/agent/context_builder.py)和[工具循环](backend/agent/runtime.py)。[统一注册表](backend/skill_runtime/registry.py)将任务关联到参数范围、资源角色和执行实现。模型通过[技能发现](backend/agent/skill_discovery.py)了解可用能力，后台作业按同一份注册信息分派。校验工具只检查任务条件，明确的查询工具执行只读操作。详细调用关系见[架构说明](项目代码编写思路.md)。

[主 Agent](backend/agent/harness.py) 使用 Deep Agents 的 create_deep_agent。LangGraph 负责模型与工具的循环，每轮最多 24 次工具尝试、2 次重规划，图的递归上限为 256，总超时 180 秒。[系统指令](backend/prompts/jinja2/system.jinja2) 按职责组合决策、澄清、操作复核、表达与[情境示例](backend/prompts/jinja2/examples/examples.jinja2)。[每轮上下文](backend/prompts/jinja2/context.jinja2) 单独注入会话事实。每轮使用独立内存检查点，结束时把最近 8 轮公开消息和任务计划随会话保存到 MySQL。中途退出时不能从尚未保存的模型步骤继续。已提交作业由后台独立跟踪。

只说下载路网时，先明确真实路网或简化路网。已明确真实路网或车流生成且没有进一步线索时，提示模型逐项说明六种范围或七种车流生成方式。已有足够信息时跳过该问题。模型自主组织正文，编号按实际展示且能唯一对应的选项核对。

[Skill 编写指南](backend/sumo_skills/README.md) 说明技能划分、六节模板和开发命令。Agent 根据名称与简介选择指南，读过指南后才能按需读取该技能的参考资料和样例。操作确定后仅开放对应的参数。任务保留最近的对话、参数来源和修正记录。用户要求暂不恢复时，前置作业完成也保留挂起状态，等用户明确要求后再恢复并重新核验。

[意图复核](backend/agent/verification/intent.py) 在目标未定、资源未绑定、澄清停滞或纠错等情况下检查回复草稿。候选操作受注册表约束，复核结果没有提交权限。[操作复核](backend/agent/verification/reviewer.py) 在指定的查询和修改操作前核对语义冲突。服务端负责资源权限、约束、版本及确认。复核服务不可用时阻止高风险修改。查询和提交后的草稿按回执核实，修改文字不能重复提交作业。[纠错策略](backend/agent/recovery/policy.py) 记录失败原因，检测重复操作与交替失败，重规划保留已完成步骤。[纠错核验](backend/agent/recovery/recovery_verifier.py) 根据当前任务的操作、参数缺口和文件绑定判断修正是否生效。重试预算耗尽时停止工具调用。

路网和车流生成在独立临时目录中写入中间文件。通过专业校验后才在输出目录按文件独占发布，目录所在卷需要支持硬链接。失败保留诊断清单。

浏览器向 `POST /api/chat` 发送 `Accept: text/event-stream`。处理期间的 `progress` 事件只包含耗时、当前操作和已核验的步骤摘要。对话保存后，`final` 返回完整回复，流内异常通过 `error` 报告。断线后以同一消息编号重试。仅需最终结果时可请求 JSON，使用同一个 Agent。点开消息上方的用时可查看处理记录，刷新后从历史恢复。未调用工具的对话不生成步骤。摘要不包含模型内部推理、文件内容或工具原始参数。

虚拟文件系统只挂载注册表列出的 Skill 文档、参考资料和文本示例。Agent 可以读取说明、管理计划和调用当前开放的 SUMO 工具。禁止在模型中直接执行脚本、遍历本机目录或改写工作区。

1. 模型根据会话和技能目录决定直接回答、澄清或阅读技能。阅读候选技能不会切换任务。选定操作后，[工具清单](backend/agent/contracts.py) 才会披露对应参数。
2. 模型可以记录计划、检查文件、查询已绑定资源、修改任务草稿或按任务编号挂起和恢复。每次调用后都会收到新的事实。程序负责资源归属、版本、参数和目录校验。
3. 模型用 Markdown 提出确认请求。服务端核对下一轮明确授权、任务实例、参数、文件版本和输出方式。恢复草稿、换文件、改参数或目录后需要重新校验。只读查询不要求执行授权。
4. [发布层](backend/agent/runtime.py) 采用模型最后一条自然语言消息。前端渲染 Markdown，单独显示附件、路径、图表和地图。模型不可用时返回系统错误状态。可以在 Loguru 日志中用事件编号和正文 SHA-256 追溯消息。
5. 后台作业先核验并登记产物。网页轮询发现终态后调用 `POST /api/chat/resume-job`，后端按用户和会话核对提交记录，信号实验直接显示后台生成的摘要，其余任务由模型根据结果生成回复，保存在提交轮次下。关闭页面时消息会延迟到下次加载。失败作业可恢复为需要重新确认的草稿。前置作业完成时，已挂起的依赖任务可以接收匹配产物，不覆盖当前其他任务。

### 升级旧会话

旧版未完成任务包含 `flow_id`。切换版本前用 `python -m scripts.migrate_agent_tasks` 只读检查。需要迁移时应先停止对库的写入，备份路径须位于受保护的目录且文件尚不存在。由数据库维护者执行 `python -m scripts.migrate_agent_tasks --apply --backup <绝对路径>`，完成后再运行只读检查，预期 changed 为 0。脚本保留历史消息和业务输入，撤销旧的确认与上传令牌，不会提交任务。备份含会话原文，请勿提交到 Git。

写入任务经用户确认后按以下路径执行。`提交工具 → MySQL 持久 Job → 本进程 async worker → 受控 SkillRuntime → netconvert 或 netgenerate → 共用验证`。两个独立技能是 `real-network-generation-skill` 和 `simplified-network-generation-skill`。加载器读取 `SKILL.md` 的 YAML frontmatter，独立 `skill.yaml` 已移除；执行函数仍由受控注册表映射，元数据不能导入任意代码。`scripts/` 提供 CLI 入口，`references/` 和 `assets/` 按需存放说明与输入示例。

车流查询和修改复用同一个结果卡片入口 `DemandChart.vue`。热力图、指定路段、计划路径与 OD 示意连线由 `DemandMap.vue` 展示。车型、时段、转向及修改前后占比由 `MetricsChart.vue` 展示，说明见 [metrics-visualization-skill](backend/sumo_skills/metrics-visualization-skill/SKILL.md)。两类图直接使用业务数据，用户不需要单独选择绘图任务。

[参数换算](backend/domain/quantities.py)按操作使用标准单位。下载路网时半径 300 米记为 0.3 公里，道路查询时同样的半径记为 300 米。明确更正后重新核验并等待确认。[校验反馈](backend/domain/validation.py)记录类型格式 E04、范围 E05、原文换算 E06、组合冲突 E07、文件用途 E08、内容质量 E09 及跨资源匹配 E10。缺少必需输入时继续按当前任务澄清。

`map-visualization-skill` 提供只读路网图、精确目标高亮和实际修改前后差异；网页支持缩放、移动、点击道路、车道/连接图层和 PNG 导出。修改确认消息绑定会话、任务、计划及源文件版本。真实路网默认下载包含道路与建筑、水域等要素的OSM，用同一份OSM依次生成NET/POLY并验证共同加载，不询问是否生成背景。不使用背景缓存或第二次背景下载；任务等待本地背景转换，失败时保留合格道路并明确提示。后续查看/仿真时可选择是否显示背景。查看包不自动加载车流。

Loguru 同时输出终端stdout与 `backend/log/app.log`（UTF-8，默认10 MB轮转、保留7天）。进程、请求、任务和会话编号可关联长链路，下载/转换成功及失败记录包含真实原因和调用位置。在根目录 `.env` 中设置 `LOG_*`、`BACKGROUND_TIMEOUT_SECONDS`、`REAL_NETWORK_TIMEOUT_SECONDS`。测试使用独立日志目录，避免与服务争用轮转文件；仅经SUMO加载检查的背景可发布。

[车流生成 Skill](backend/sumo_skills/traffic-generation-skill/SKILL.md) 支持七种方法，包括随机车流、指定起终点（Edge ID）、经纬度 OD、分区 OD、转向比例、检测器计数、GPS 轨迹。随机默认选择路网和轻/中/重，固定边界采样、泊松发车、0–3600 秒、passenger、seed42；指定总数时采用条件泊松过程，在时段内精确生成该数量并逐车校验。仅指定流率或拥堵等级时，实际数量会波动。单组 Edge OD 需提供起点、终点、车辆总数或小时流率（二选一），默认时段 0–3600 秒，可选途经道路。多组 Edge OD 可上传 [CSV 示例](backend/sumo_skills/traffic-generation-skill/assets/edge_od.csv)，每行独立指定时段及总数或小时流率。输入通过加号上传或从右侧添加，绑定用户、会话和源路网版本。产物在右侧“车流”查看/下载。routeSampler 需要 NumPy，新增安装记录见根目录 new_requirements.txt；其他已存在依赖不重复安装。具体字段和例子见 [使用教程](md文档/教程.md)。

方法未定时，Agent 可先保存路网、仿真时段等共用信息，澄清后再选择具体方法。[方法说明](backend/sumo_skills/traffic-generation-skill/references)按需读取。旧版分方法的车流任务可通过上文的一次性迁移脚本检查并迁移，不改历史产物。

命令行使用同一份注册和执行代码。参数 JSON 需指定 `method`、实际源路网路径 `source_file` 与匹配的 `source_sha256`。文件驱动的方法还需按角色提供 `input_files`。先替换 [示例](backend/sumo_skills/traffic-generation-skill/assets) 中的路径、摘要和道路标识。

```shell
python backend/sumo_skills/traffic-generation-skill/scripts/generate.py --parameters params.json --output-dir new-output
```

### 业务编排与文件分析

[注册表](backend/skill_runtime/registry.py) 区分可执行技能和只读指南。两份指南均由同一个 Agent 按需读取，不提供独立执行入口。

| 指南 | 适用场景 |
|---|---|
| [任务编排](backend/sumo_skills/task-orchestration-skill/SKILL.md) | 同一需求要求先生成路网再生成车流。保存车流目标，等待前置路网成功后恢复，两个阶段分别确认。 |
| [文件分析](backend/sumo_skills/file-analysis-skill/SKILL.md) | 检查表头、用途、文件版本和关联编号，区分已接收、已绑定和已通过业务预检。 |

[只读文件工具](backend/agent/tools/files.py) 可以列出当前会话资源、检查文件摘要、比较同一角色的最近两次绑定以及预检车流输入。模型每类最多读取 50 份资源。任务为每个角色保留最近 8 次绑定记录和版本号，文件仍由工作区管理。未绑定路网时只能核对可独立验证的数据，投影、匹配和路线检查以执行阶段的实际结果为准。

点击输入框左侧的加号或把文件拖到输入框。浏览器逐个调用 POST /api/uploads，提交 user_id、session_id 和 file，取得 resource_id。暂存只检查文件结构，既不新建对话轮次也不授权任务。右侧资源可直接加入草稿，移除不会删除原件。点击发送时，POST /api/chat 随消息提交 attachments 数组，每项仅含 type 和 resource_id。可只发文字、只发附件或一起发送。模型可先检查附件，待用途明确后再绑定。绑定时核对用户、会话、文件摘要及角色。附件不能同时作为执行授权。

[字段映射](backend/agent/tools/column_mapping.py) 只使用候选表头和说明。优先使用支持的标准列与同义列，必要时由模型针对允许的字段提出受控建议。校验拒绝冲突和越界映射。模型可依据文件证据说明字段对应关系，执行时复核文件完整性。CSV 原件始终可下载。映射仅改变列名，无法代替单位换算、坐标投影和数据校验。

### 查询和修改已有车流

可从本会话右侧发送已生成的车流，系统会关联其源路网。也可以通过输入框加号上传路网 `.net.xml` 和车流 `.rou.xml`，或直接发送允许访问的文件路径。两份文件可以一起或分次提供。若不匹配，按提示更换其中一份即可。

- `traffic_query` 调用 `traffic-query-skill`。支持基本信息、车型分布、发车时间分布、OD 分布、道路车流、车辆路径、路口转向比例。可直接问“每 15 分钟统计一次发车量”或“有多少辆车计划经过 A1B1”。聊天里自动附上可用的图表。道路按车辆去重，转向按经过次数计数。图表显示计划需求，实际拥堵与到达时间需要仿真输出。
- `traffic_edit` 调用 `traffic-edit-skill`。支持按数量增减车辆、按指定起终点增减车流、整体或指定道路缩放、重新分配车型、按比例绕行。普通增加复用已有路线和时刻，可选车型。指定 OD 增减需明确起终点、数量、开始和结束时间及车型。新增按条件泊松发车，固定数量，在指定时段内随机分布。减少从符合条件的已有车辆中无放回抽取，可明确选择全部车型。确认摘要后才生成新版本。
  - 绕行比例以途经目标道路的全部车辆为基数。系统先筛查可行路线，再从可绕行车辆中抽取，保持起终点、发车时间和车型。数量不足时展示可实现比例和原因，受限车辆保留原路线。
  - 指定 OD 增减和绕行可在确认前查看计划，完成后从消息或车流卡片查看核验过的结果。NetEdit 高亮当前路线，绕行前后同步查看。右侧按路线分组，点击 Edge ID 或道路名称可切换到叠加图并定位。长度按路线上的路段长度求和。历史车流缺少路线对比记录时不显示该入口。
- 例如“重新分配为 70% 乘用车、20% 货车和 10% 公交车”。支持乘用车、货车、公交车和自行车。系统保持总量、原路线和发车时间，按整数辆分配。只指定部分比例时，其余份额按未指定的原有车型比例分配。路线权限无法满足要求时会提示调整。

后台用无界面的 SUMO 加载完整文件，并检查所用路段、转向和车型权限。支持逐车 `vehicle` 的内嵌路线和引用路线。带明确起终点的 `trip` 可参与基本统计，缺少完整路线时不能推算途经路段。含未展开的 `flow`、车型或路线分布的文件需先转换为逐车记录。

随机等级用有效车道公里和出入口车道数估算初始发车率，再用原生 SUMO 递增试跑、细化区间并按需换种子复测。根据低负载参照速度、停驶、排队及单位时间行驶总里程选择发车率。缓存绑定 NET 内容（含信号）、车型、工具及采样参数，实际待发布路线按请求时段完整试跑；最多3次反馈调整后仍未达到目标会明确提示。资源卡区分计划量、进入量、完成量和等待发车，并显示实际速度、排队总长与延迟。`TRAFFIC_*` 配置在根目录 `.env` 中调整。

在确认阶段同时指定新目录并要求提交时，系统先展示更新后的参数，请再回复“确认”。真实路网下载失败后，可在同一会话紧接着回复“请重试”，沿用上一次已确认的范围和输出设置。若地名解析失败，重试仅重新解析地名，仍需确认范围。

确认提交后在聊天中显示正在处理；任务成功、失败或取消后追加一次简要结果通知，重新加载历史时根据持久化 Job 重建，不因轮询重复追加。失败通知区分下载、转换和必要校验。右侧只展示成功资源，不再显示任务记录或异常堆栈；正在执行的任务可回复“取消生成”。有多个任务时，请按提示补充任务编号。

默认产物目录为 `outputs/<安全用户标识>__<归属摘要>/session_001_<会话创建时间>/output_<任务时间>/`。相同请求重放沿用原任务。真实路网产物包含 OSM、NET 和成功转换的 POLY。简化路网及其派生编辑不下载背景。成功任务的清单移入内部工作区，仍可由资源栏下载。原件和已有版本不会覆盖。

生成或修改路网、车流时，用户必须选择输出位置。选择“默认目录”会在当前会话下创建新的时间目录。选择“自定义目录”后需要提供后端可写的文件夹绝对路径（例如 D:\SUMO）。也可以在最初的需求中直接说明目录。确认摘要展示实际选择，改目录后须重新核对并确认。只读查询无需选择目录。

每位用户最多同时保留 100 个会话。编号从 `session_001` 开始递增，删除会话后保留原文件，也保留已分配的最大编号。例如已有 `session_010`，删除 `session_001` 后新建的会话为 `session_011`。升级前的会话与输出文件夹保留原名。左侧按最近活动排序，编号旁显示创建时间，悬停可查看完整时间。会话及资源归属使用内部 UUID。

右侧路网和车流仅为生成或修改的成果显示独立卡片，按完成时间倒序排列，时间均为北京时间。真实路网会注明区域方式，例如“真实路网_边界框（bbox）”。车流总数按最终计划文件统计，运行指标保留在元数据中。

展开成果的“资源文件”可查看直接使用的源路网、源车流及辅助输入，支持重新发送和下载。上传路网用于车流生成后，可在车流卡片下查看。多个成果共用的输入会在各自卡片下列出，已生成的源文件也保留自己的卡片。仅用于查询或尚未关联成功成果的上传文件收在对应标签页底部的“未关联的输入文件”中。

升级已有部署时，可用 `python scripts/migrate_region_inputs.py` 预检查历史路网范围文件。核对后加 `--apply` 备份并补齐有明确会话和文件摘要记录的上传元数据，再执行一次预检确认剩余数量。上传原件和目录位置保持不变。

Windows 本机默认打开 NetEdit 实时预览。后台为当前会话创建独立预览进程，在临时副本上自动计算一次路口（F5），刷新后网页才显示路网视图区。原文件保持不变。修改前后可并排观察，滚轮或加减键缩放，拖动或方向键平移。点击“路口细节”可查看单条目标道路的终点路口。蓝色为选中的对象，底栏列出关联变化。预览只转发导航指令，关闭或停止请求约 35 秒后回收对应进程。需要查询属性、叠加连接或导出图片时选择“属性与叠加对比”。

文件收集支持浏览器上传、从右侧发送可复用的文件、直接输入后端可读的绝对路径。默认共享输入目录为 `workspace/inputs`，也可通过 `LOCAL_INPUT_ROOTS` 配置多个用分号分隔的绝对目录。请只开放用于共享的仿真数据目录。配置生效后，这些目录中的受支持文件可被本服务的所有用户按路径导入。已登记的生成文件仍按所属用户和会话校验。其他位置的文件请用上传按钮。

查询路网、修改路网和生成车流时，可以从当前会话右侧添加路网，或点击输入框左侧的加号提供独立的 .net.xml。已有路网时，可在任务中回复“更换路网”。对比查询会分别收集两个不同的路网。上传的路网通过校验后可在当前会话复用。

分区 OD、转向比例等任务支持在车流文件收集时一次选择多份文件，系统按内容识别用途。每条消息最多 12 份，总计不超过 64 MiB，单份普通输入最多 10 MiB，单份 .net.xml 或 .rou.xml 最多 64 MiB。不同来源的资源都按用户与会话校验。查询、预览、下载和任务相关接口须传递对应的 session_id。

页面采用左侧会话管理、中间聊天、右侧仿真资源三栏布局。左栏支持新建、选择和删除会话，标题下显示会话短编号；删除同步到后端，保留生成文件和任务记录。聊天历史、当前任务、挂起任务、已选路网及资源列表按会话隔离。HTTP 接口 `GET /api/sessions?user_id=...` 列出会话，`POST /api/sessions` 接收 `{ "user_id": "U0001" }` 创建会话，`DELETE /api/sessions/{session_id}?user_id=...` 删除自己的会话；前端为聊天、历史、资源和上传携带当前 `session_id`。API、领域模型、持久JSON和数据库列统一使用 `user_id`，不接受旧身份别名；所有后台生成必须显式绑定会话。当前流程结束后，执行器恢复同一会话最近挂起的任务，并重新核验生成或修改确认。

保留 E_Agent 的 6 个自然月滑动会话空闲超时：仅用户消息更新活动时间，浏览历史、切换会话和轮询资源不续期。到期月没有对应日期时取月末同一时刻。严格超过期限后，下一条消息清除旧任务和焦点、关闭旧会话并创建新会话；HTTP 返回实际 session_id，前端自动切换。历史和输出不删除，过期快照不可恢复，过期上传不会写入文件。后端记录 turn_id、每轮顺序及请求/任务/会话日志，前端省略 Turn 标题。

简化路网的 `nx×ny` 表示核心路口数量，外围道路默认向外延伸一个道路长度；仍只收集规模、道路长度、车道数三个参数，固定双向。

简化路网的输出为 `simplified_network_<时间后缀>.net.xml`，修改后的路网为 `edited_network_<时间后缀>.net.xml`。后端将上传原件和路径导入快照保存在 `workspace/uploads`，成功任务清单归档于 `workspace/manifests`。修改车道数时，由 SUMO 根据原有道路去向重新分配目标道路和上下游的车道连接，也可明确指定已有的左转、直行或右转方向。

生成与修改共用结构、权限、SUMO 实际加载及严格 duarouter 检查。真实路网额外进行最大弱连通子网提取和有依据的连接修复，原始备份与处理历史保留在 workspace/network_backups。规则网格和编辑版本不额外删减连通分量。技术质量状态保留在后台记录，前端不显示“待检查”徽标。严格路由批次中止时，未返回路径记为 unresolved，不算成已证实不可达。

新增 `network-query-skill`（只读查询）和 `network-edit-skill`（确认后输出新版本），支持中文道路名、别名、道路/路口/车道/连接查询，以及限速、删路、车道数、权限、单向化、连接、裁剪和新增道路八类编辑。多轮参数收集、所有权、源版本摘要和重复请求保护复用现有机制。完整对话与参数示例见 [使用教程](md文档/教程.md)。

## 环境准备

需要 Python 虚拟环境 `.venv`、uv、MySQL、Node.js/npm，以及 SUMO 的 netconvert、netgenerate、sumo、duarouter。配置 `SUMO_HOME` 或确保这些工具在 PATH。无需额外安装 sumolib/traci；文件上传依赖 python-multipart、pyshp、pyproj，已纳入 requirements.txt。

根 `requirements.txt` 是完整运行依赖清单；`new_requirements.txt` 持续记录新增安装及用途，不代替全量清单。已经移除的测试依赖标记为历史记录。以下命令供用户自行执行，不会自动安装或启动 Docker：

```powershell
cd 'D:\SUMO Agent'
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
```

## 先配置 MySQL 专用库

选择以下一种方式：

- **Compose MySQL**：把根 `.env.example` 另存为根 `.env`，设置 `MYSQL_ROOT_PASSWORD`、`MYSQL_DATABASE=sumo_agent`、`MYSQL_USER`、`MYSQL_PASSWORD`；模板普通账号为 `sumo_agent`，两项密码留空，使用前填写不同的强密码。已有 `.env` 时手工合并，勿覆盖。确保 Docker Desktop / Docker 引擎正在运行，再从仓库根执行 `docker compose up -d`（或 `docker compose up -d mysql`），等待初始化完成。当前 Compose 只有 MySQL，不是一键启动整个应用。
- **已有本机 MySQL**：由管理员确认 `sumo_agent` 专用库及普通连接账号已存在，并授予该库建表和读写权限；后端 URL 可以使用本机 `127.0.0.1:3306`。已经配置好的数据库不必重新初始化。

根 `.env` 被 Git 忽略，由 Compose 和后端共同读取；同名进程环境变量优先于文件配置。Compose 对上述四项使用 `${变量名:?错误说明}` 强制非空，不内嵌密码，也没有弱密码回退值。`MYSQL_USER` 是 MySQL 连接账号，与 `users` 表中的应用用户不是同一概念。

根 Compose 项目名为 `sumo_agent`，只包含 `mysql` 服务，映射 `127.0.0.1:43306`；容器名为 `sumo-agent-mysql`，数据卷键与实际名称均为 `sumo_agent_mysql_data`。挂载 `./mysql/initdb:/docker-entrypoint-initdb.d:ro`，首次使用新空数据卷时创建配置的库及连接账号，并执行 `001_init_sumo_agent.sql`。该 SQL 与 ORM 一致，建立 `users`、`dialogue_states`、`simulation_jobs`、`simulation_networks`；`users` 包含自增主键 `id` 及 `user_id`、`nickname`、`created_at` 基础资料字段，不含会员或手机号字段。当前未接入注册、登录、鉴权或用户资料管理 API。

初始化变量和 SQL 仅在新空数据卷首次初始化时生效；旧卷不会重跑 SQL，修改 `.env` 不能修改旧账号密码，也不会迁移旧表结构。保留已有数据卷，不通过删卷重置。后端启动仍通过 SQLAlchemy `create_all` 补建缺失表，不负责 `CREATE DATABASE` 或旧 schema 迁移。运行和数据库集成测试均只使用 MySQL，连接驱动统一为 `mysql+aiomysql://...`。

## 配置后端

后端从项目根目录的 `.env` 读取本地配置。进程环境变量优先，缺少的字段使用 `backend/config/config.py` 中的默认值。`.env.example` 仅作为公开模板，运行时不会读取它。

首次配置时将 `.env.example` 复制为根目录的 `.env`，填写大模型、MySQL 和 SUMO 配置。使用信号策略对比时，另按[MyLight 接口说明](docs/mylight-api.md)设置服务地址和必要的密钥。`DATABASE_URL` 中的账号、密码和库名应与实际数据库一致，密码中的特殊字符需要百分号编码，例如 `@` 写成 `%40`。

已有 `.env` 时只补缺项，保留已有值。新增后端配置时同步维护 `config.py`、`.env.example` 和本地 `.env`，两个配置文件保持相同的分组、注释和字段顺序。提交时仅包含模板和代码，真实凭据留在本地。

`backend/config/config.py` 的 Settings 通过绝对路径读取仓库根 `.env`，不依赖启动目录；系统环境变量可覆盖同名配置。后端配置名不区分大小写，Compose 变量请使用模板中的大写名称：

| 环境变量 | 默认值 / 用途 |
| --- | --- |
| `LLM_MODEL` | 空；填写可用模型名 |
| `LLM_BASE_URL` | `https://api.openai.com/v1`，兼容服务入口 |
| `LLM_API_KEY` | 空；填写自己的密钥 |
| `DATABASE_URL` | 空；MySQL `mysql+aiomysql` URL |
| `SKILL_ROOT` | 后端 `sumo_skills/`，存放具体技能包 |
| `OUTPUT_ROOT` | 仓库根 `outputs/`，新任务输出 |
| `WORKSPACE_ROOT` | 仓库根 `workspace/`，路网处理备份与诊断 |
| `SUMO_HOME` | 空；可填写 SUMO 安装目录 |
| `NETCONVERT_BINARY` | `netconvert`；可指定可执行文件绝对路径 |
| `SKILL_TIMEOUT_SECONDS` | `240` |
| `HTTP_TIMEOUT_SECONDS` | `45` |
| `MAX_CONCURRENT_JOBS` | `1`，单进程内任务并发数 |
| `OSM_USER_AGENT` | `SUMO-Agent/0.1 local research`，建议填写有效联系信息 |
| `LOG_LEVEL` | `INFO`，终端日志级别 |
| `LOG_FILE_LEVEL` | `DEBUG`，`backend/log/app.log` 的日志级别 |

`SKILL_ROOT`、`WORKSPACE_ROOT` 的相对路径相对于后端目录解析，而非启动时的工作目录。

## 启动

数据库就绪后，推荐从仓库根目录使用开发命令启动，保持单个 Uvicorn worker：

```powershell
cd 'D:\SUMO Agent'
.\.venv\Scripts\Activate.ps1
python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000 --reload
```

监听地址由 Uvicorn CLI 的 `--host`、`--port` 参数决定；8000 是 Uvicorn 常用默认端口，不是 FastAPI 规定。也可在同一环境、仓库根目录执行 `python -m backend.main`，该可选包装入口固定使用 `127.0.0.1:8000`，不读取 `.env` 中的监听变量；需要更换地址或端口时使用上述 CLI。

`--reload` 仅用于开发：文件变更触发的重启会中断正在执行的 Job，任务不能保证自动续跑；有生成任务时避免触发重启。始终保持单 worker，不添加多 worker 配置。

Windows 开发重载使用的 Selector 事件循环不支持原生 asyncio 子进程；执行器会在独立 Proactor 线程运行 netconvert，并在取消/超时后等待进程退出。健康检查会实际执行 `netconvert --version`，不只检查文件是否存在。

所有后端导入统一为 `backend.*`，Uvicorn 应用路径为 `backend.api.app:app`。不要切到 `backend/` 后把 `api` 等目录作为顶级包导入，也不要将 `backend/` 加入 `PYTHONPATH`，以免同一源码加载为两套模块。

前端依赖由用户自行安装，在另一终端运行：

```powershell
cd 'D:\SUMO Agent\frontend'
npm install
npm run dev
```

打开 `http://127.0.0.1:5173/`；后端接口文档为 `http://127.0.0.1:8000/docs`，健康检查为 `http://127.0.0.1:8000/health`。前端按 Vue 组件拆分聊天、任务和路网展示；Vite `/api`、`/health` 代理均指向 `http://127.0.0.1:8000`，修改后端端口时同步修改两处代理。完整命令见 [启动命令.md](启动命令.md)。

## 测试与使用边界

正式应用不依赖 `tests/`：后端启动、Agent 和 Skill 加载、路网生成与前端构建均不需要该目录，该目录仅在本地保留，仓库中不包含测试脚本和测试结果。以下测试命令仅适用于保留该目录的开发环境。测试代码单向调用正式代码；运行依赖使用根 `requirements.txt` 和前端 `package.json` 安装。隔离回归会在不含 `tests/` 的临时源码副本中检查后端导入、Agent/Skill 加载、实际网格生成，并在提供专用测试库时验证应用启动和健康检查。

完整回归使用 `.venv/Scripts/python.exe tests/run_isolated_mysql_suite.py`，分配唯一的 `sumo_agent_test_*` 新库，不回退业务库。测试仅清理本次登记的数据；迁移专项只删除自己创建的唯一子库。另运行 `node --test tests/frontend_upload_regression.mjs` 与 `npm --prefix frontend run build`。直接 discover 未配置隔离库时会跳过数据库项，不能称完整验证。可复用命令与联调入口见 本地 `tests/README.md`。

浏览器和模型可单独验证。以下两个命令分别创建独立测试库，需在本机已配置 Docker、MySQL 和 SUMO。

- 用 `.venv/Scripts/python.exe tests/run_isolated_mysql_suite.py live_composer` 验证常驻附件入口、侧栏引用、文字与文件联合发送以及刷新回显。需先启动 Vite，本机安装 Edge 和 Playwright。测试将浏览器请求转给隔离的 FastAPI 应用，模型使用可控输出。
- 用 `.venv/Scripts/python.exe tests/run_isolated_mysql_suite.py live_deep_agent` 验证真实模型的工具调用、目录选择、授权、简化路网生成、重新上传查询以及先发文件再说明需求。会消耗模型 API 配额。真实区域下载还需单独验证外网可用性。

`user_id` 仅做本地资源归属隔离，不是认证凭据，不能防止他人伪造身份。本项目应保持本机访问；尚未提供多用户鉴权、分布式 worker 或多进程任务协调。Job 持久化不等于跨进程任务可无损续跑，不要使用多个 Uvicorn worker。

真实请求按范围选择下载路径：小范围优先使用 OSM 标准 map API，失败后切换 Overpass；大范围直接使用 Overpass。应用不会因为面积或半径拒绝合法输入，也不再设置固定 OSM/NET 体积上限；外部服务配额、配置的总执行时间和机器资源仍可能影响整城任务。Overpass 最多三轮，每轮先尝试不同服务；轮间等待 2 秒、4 秒，429 尊重 Retry-After，确定的数据库缺失错误不反复请求。HTTP 200 HTML 错误页会被识别并记录实际原因，不会交给 netconvert。坐标/bbox 可跳过 Nominatim。地名歧义、网络、限流、超时、区域无可行驶道路、转换或校验失败都有可能导致任务未完成；离线测试不能证明公网可用性。

### 在终端跟踪一次任务

启动后端后，终端默认显示中文业务阶段。通过 `[Agent]` 查看模型选择的工具及回复来源，授权检查见 `[用户确认]`。确认后从 `[任务提交]` 开始按 `job=` 后的 8 位编号跟踪后台执行。提交前使用 `req=` 后的请求短编号。每次对话请求有自己的编号。

在 `backend/log/app.log` 中搜索短编号，可找到完整请求、任务和会话编号，以及 PID、代码位置、具体工具用途和脱敏异常栈。并发任务的短编号可能重复，排查时结合完整编号和时间。文件默认按 10 MB 轮转、保留 7 天。将 `LOG_LEVEL` 调为 `DEBUG` 可在终端临时展开调试记录，文件级别由 `LOG_FILE_LEVEL` 独立控制。修改环境变量后需要重启后端。

| 终端结果 | 含义 |
|---|---|
| `SUCCESS` | 结果已保存并登记，通过相应的必要检查 |
| `WARNING` | 结合阶段判断。可能是下载重试、路径待复核、背景不完整或车流负载未达目标 |
| `ERROR` | 查看失败阶段和原因。外部程序异常可按编号查看具体工具和退出码 |
| `INFO` | 当前进度、等待输入、正常取消或尚在准备的关联资源 |

路网校验按车型和允许的转向区分入口、出口与内部道路。边界延伸道路会增加强连通分量数量，单凭这一数量不会判定路网异常。系统还会检查孤立区域、内部意外断路，以及入口能否通向出口。用户上传路网时优先检查小客车，专用路网选择可通行的车型。

发布路网时必须通过结构、车型权限和 SUMO 加载校验。修改任务还核对实际修改范围及目标属性，指定 OD 车流必须满足原始起终点和途经道路。随机抽样用于诊断，不代替对指定任务的检查。

| 质量状态 | 含义 |
| --- | --- |
| `pass` | 本次有限检查通过，不能推断任意起终点都可达 |
| `advisory` | 可用路网有局部通行限制，保留结果并提示核对实际路线 |
| `review_required` | 路网分离、无有效探测路线、探测不完整或修改后可达性意外下降等，需要复核，已通过强制检查的结果仍可使用 |
| `fail` | 必要校验失败，禁止发布 |

路径探测默认按道路角色分层抽取 24 组起终点，固定种子为 42。修改路网时优先覆盖目标道路，并对比原有转向和可达性。修改前后每种车型均不超过 256 条可用道路时，会在连接图上全量对比该车型的起终点组合。更大路网对比相同的抽样组合，同时检查全网消失的转向。

日志分别给出成功、不可达、端点无效和未确认的组数。工具出错、超时或批次中断时，未确认的组不能直接判为不可达。合法单行和禁转也可能使部分起终点不可达。探测组数与随机车流的计划量、实际进入量和完成量分别记录。

## 源码与资料

以下目录展示主调用路径和部分路网技能。

```text
SUMO Agent/
├── backend/                     # Python 包 backend
│   ├── main.py                  # 固定 127.0.0.1:8000 的可选启动包装
│   ├── api/                     # backend.api，HTTP API
│   ├── config/config.py         # 读取仓库根 .env
│   ├── service/                 # 会话、文件和资源服务
│   ├── agent/                   # 对话入口、上下文构建与模型调用循环
│   │   └── tools/               # 文件检查、业务校验、查询与任务提交
│   ├── domain/                  # 会话与任务状态、更新规则、执行授权
│   ├── prompts/                 # 模型指令和示例
│   ├── skill_runtime/           # Skill 注册、任务定义、参数约束与执行
│   ├── sumo_skills/             # 具体 SUMO 技能包
│   │   ├── real-network-generation-skill/
│   │   │   ├── SKILL.md         # 技能说明
│   │   │   ├── references/      # 区域模式说明
│   │   │   └── scripts/         # 具体技能脚本
│   │   └── simplified-network-generation-skill/ # 固定双向网格技能
│   ├── uploads/                 # 会话附件暂存、文件解析与业务导入
│   ├── infrastructure/sumo/     # 路网和车流处理
│   ├── simulation/              # 后台作业调度与执行
│   └── persistence/             # 数据库模型与数据访问
├── frontend/                    # Vue/Vite 前端
├── tests/                       # 离线单测与可选 MySQL 集成测试
├── outputs/                     # 按用户/会话/时间运行目录保存新产物
├── workspace/                   # 上传原件与运行工作区
├── docker-compose.yml           # 仅 MySQL
├── mysql/initdb/001_init_sumo_agent.sql # 新空卷初始化表结构，与 ORM 一致
├── .env.example                 # 后端与 Compose 共用配置模板
├── requirements.txt             # 当前完整运行依赖
└── new_requirements.txt         # 新增依赖与历史安装记录
```

架构说明见 [项目代码编写思路.md](项目代码编写思路.md)。

`参考代码/`、`笔记/` 保留为本地研究资料，和 `tests/`、`outputs/`、`workspace/`、真实 `.env*` 一起由 `.gitignore` 忽略，`.env.example` 例外。忽略规则不会删除文件，也不会自动取消已跟踪文件。

模型服务需支持 function calling、动态工具清单和结构化输出。业务控制入口见 [Agent 工具](backend/agent/turn.py) 与 [执行注册](backend/skill_runtime/registry.py)。

源码归属及各参考项目许可证仍待逐项核实，本仓库不据此声明新的开源许可证。OSM 数据须遵守 OpenStreetMap 署名与 ODbL 要求，见 [OpenStreetMap copyright](https://www.openstreetmap.org/copyright)；参考资料的许可不能自动视为本项目源码许可。
