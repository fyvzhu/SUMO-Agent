## SUMO Agent

面向本地单用户的对话式真实 SUMO 路网生成原型。仓库根目录为 `SUMO Agent`，后端源码扁平放在 `backend/`，统一使用 Python 包名 `backend.*`；Vue 前端位于 `frontend/`，不再依赖电商服务。

当前业务只包含真实路网生成、任务状态/取消、路网列表及产物下载。规则简化路网、随机车流、仿真运行、信号控制、指标计算和数字人不在当前实现范围内；目录名 `simulation` 目前承载生成任务调度，不代表已实现交通仿真。

## 输入与执行链路

真实路网只接受三种区域模式，坐标均为 WGS84：

| `area_mode` | 必需参数 | 示例 |
| --- | --- | --- |
| `place_radius` | `location`, `radius_km` | 详细地址及半径 1 km |
| `coordinate_radius` | `center_lon`, `center_lat`, `radius_km` | 经度 116.397、纬度 39.908、半径 1 km |
| `bbox` | `bbox=[west,south,east,north]` | `[116.39,39.90,116.41,39.92]` |

模式参数互斥；半径必须大于 0 且不超过 10 km，最终区域面积不超过 400 km²；不支持跨日期变更线区域。半径模式转为外接 bbox 获取道路，生成范围并非严格圆形裁切。

可选参数：`vehicle_classes` 默认 `["passenger"]`，支持 `passenger/bus/truck/bicycle/pedestrian`；`tls_type` 为 `static`（默认）或 `actuated`；`include_pedestrians` 默认 `False`；`network_name` 可省略，指定时只允许字母、数字、下划线和连字符，并排除 Windows 保留设备名。

LangChain 使用 `with_structured_output` 和 Pydantic schema，通过结构化工具调用生成扁平的 `routes/commands`；服务端构造 `TurnPlan`，只保留 `task/chitchat` 两轨。知识解释由 chitchat 回答，不再注册独立 knowledge 轨道。缺参或歧义先澄清，历史、暂停任务和多轮补参继续保留。任务使用 YAML 工作流的 `start/collect/action/end` 四类节点，用户确认后才提交生成。

执行链：`Action → MySQL 持久 Job → 本进程 async worker → 受控 SkillRuntime → 固定 HTTPS Nominatim / Overpass → netconvert`。LLM 不直接执行命令或指定输出路径。技能分为两层：`backend/skill_runtime/` 提供通用执行、模型、加载与注册；`backend/sumo_skills/real-network-generation-skill/` 保存具体技能的 `SKILL.md`、`skill.yaml` 和 `scripts/`。技能 ID 统一为 `real-network-generation-skill`，原 `skill/`、`skills/` 目录已移除。

新产物保存在根 `outputs/<安全用户标识>__<归属摘要>/output_年月日_时分秒_微秒/`。每个新任务分配独立目录，相同请求重放沿用原任务；同一时刻的冲突通过排他创建和微秒递增处理。成功目录内只有 `manifest.json`、`real_network_<时间后缀>.osm.xml`、`real_network_<时间后缀>.net.xml`，文件前缀固定；network_name 保留在参数和摘要中。manifest 保存任务、参数、来源、统计和转换日志，原 metadata/log 下载接口继续可用。旧 `workspace/` 产物保留在原位并仍可下载，不自动移动或覆盖。

## 环境准备

需要可用 Python 虚拟环境 `.venv`、uv、MySQL、Node.js/npm，以及本机已安装的 SUMO。确保 `netconvert --version` 可执行，或配置 `NETCONVERT_BINARY`/`SUMO_HOME`。当前真实路网转换不需要额外 `pip install sumolib traci`。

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

首次配置时将根 `.env.example` 另存为根 `.env`，在同一个文件填写 LLM、MySQL、DATABASE_URL 及 SUMO 配置；已有文件只合并缺少字段，不再建立后端独立配置文件。`DATABASE_URL` 的账号、密码必须对应实际 MySQL 连接账号；使用 Compose 新库时与根 `.env` 的 `MYSQL_USER`、`MYSQL_PASSWORD` 一致，库名为 `sumo_agent`。生产密码不能使用模板占位值。连接 URL 中的账号密码特殊字符需要百分号编码，例如 `@` 写为 `%40`。

`backend/config/config.py` 的 Settings 通过绝对路径读取仓库根 `.env`，不依赖启动目录；系统环境变量可覆盖同名配置。后端配置名不区分大小写，Compose 变量请使用模板中的大写名称：

| 环境变量 | 默认值 / 用途 |
| --- | --- |
| `LLM_MODEL` | 空；填写可用模型名 |
| `LLM_BASE_URL` | `https://api.openai.com/v1`，兼容服务入口 |
| `LLM_API_KEY` | 空；填写自己的密钥 |
| `DATABASE_URL` | 空；MySQL `mysql+aiomysql` URL |
| `SKILL_ROOT` | 后端 `sumo_skills/`，存放具体技能包 |
| `OUTPUT_ROOT` | 仓库根 `outputs/`，新任务输出 |
| `WORKSPACE_ROOT` | 仓库根 `workspace/`，旧资源读取 |
| `SUMO_HOME` | 空；可填写 SUMO 安装目录 |
| `NETCONVERT_BINARY` | `netconvert`；可指定可执行文件绝对路径 |
| `SKILL_TIMEOUT_SECONDS` | `240` |
| `HTTP_TIMEOUT_SECONDS` | `45` |
| `MAX_CONCURRENT_JOBS` | `1`，单进程内任务并发数 |
| `OSM_USER_AGENT` | `SUMO-Agent/0.1 local research`，建议填写有效联系信息 |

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

从仓库根目录使用标准库 `unittest discover` 运行测试，无需 pytest。离线单元测试使用模拟依赖和本地 fixture；数据库部分仅做 MySQL 集成测试，使用独立的 `TEST_DATABASE_URL`，不回退到业务 `DATABASE_URL`。测试库名必须以 `sumo_agent_test_` 开头，由用户或管理员提前创建并授权；测试会清理测试表，应使用专用测试账号和空测试库，不能连接业务库。未配置 `TEST_DATABASE_URL` 时数据库集成测试自动 skip，离线单元测试继续执行；检查输出中的跳过原因，不能把跳过当作 MySQL 已验证。命令见 [启动命令.md](启动命令.md)。

真实 OSM 和 LLM 验证应显式单独运行，分别需要外网/SUMO 与模型服务/密钥；离线验证不会证明这些服务可用。

`sender_id` 仅做本地资源归属隔离，不是认证凭据，不能防止他人伪造身份。本项目应保持本机访问；尚未提供多用户鉴权、分布式 worker 或多进程任务协调。Job 持久化不等于跨进程任务可无损续跑，不要使用多个 Uvicorn worker。

真实请求依赖公网 Nominatim 与固定 Overpass HTTPS 服务。每个 Overpass 地址最多请求 3 次，两次重试分别等待 2 秒、4 秒，主地址耗尽后切换备用地址；HTTP 200 的错误页面也会被拒绝并重试。整个技能仍受配置的总超时约束，取消也会停止等待。地名歧义、DNS/TLS/代理故障、外网不可达、服务限流、超时、区域无道路或 netconvert 失败均可能使任务失败；此时检查任务错误、产物元数据和可用日志，补充明确地址或改用坐标/bbox。坐标与 bbox 可跳过地理编码，仍需要 Overpass，离线测试通过不保证外网请求成功。

## 源码与资料

目录布局如下，原后端业务源码已直接放入 `backend/`，没有内层同名业务包：

```text
SUMO Agent/
├── backend/                     # Python 包 backend
│   ├── main.py                  # 固定 127.0.0.1:8000 的可选启动包装
│   ├── api/                     # backend.api，HTTP API
│   ├── config/config.py         # 读取仓库根 .env
│   ├── domain/ engine/ plan/    # 领域状态与对话计划
│   ├── task/ flow_config/       # Action 与 YAML 工作流
│   ├── skill_runtime/           # 通用执行、模型、加载与注册
│   ├── sumo_skills/             # 具体 SUMO 技能包
│   │   └── real-network-generation-skill/
│   │       ├── SKILL.md         # 技能说明
│   │       ├── skill.yaml       # 技能契约，ID real-network-generation-skill
│   │       └── scripts/         # 具体技能脚本
│   ├── infrastructure/sumo/    # 网络下载与转换
│   ├── simulation/ model/      # 持久任务、调度与数据模型

├── frontend/                    # Vue/Vite 前端
├── tests/                       # 离线单测与可选 MySQL 集成测试
├── outputs/                     # 按用户/时间运行目录保存新产物
├── workspace/                   # 兼容读取旧产物
├── docker-compose.yml           # 仅 MySQL
├── mysql/initdb/001_init_sumo_agent.sql # 新空卷初始化表结构，与 ORM 一致
├── .env.example                 # 后端与 Compose 共用配置模板
├── requirements.txt             # 当前完整运行依赖
└── new_requirements.txt         # 新增依赖与历史安装记录
```

架构说明见 [项目代码编写思路.md](项目代码编写思路.md)。

`参考代码/`、`笔记/` 保留为本地研究资料，和 `tests/`、`outputs/`、`workspace/`、真实 `.env*` 一起由 `.gitignore` 忽略，`.env.example` 例外。忽略规则不会删除文件，也不会自动取消已跟踪文件。

结构化路由参考 [LangGraph typed router](https://github.com/langchain-ai/langgraph/blob/main/examples/rag/langgraph_adaptive_rag.ipynb) 与 [LangChain schema validation](https://github.com/langchain-ai/langchain/blob/master/libs/langchain_v1/langchain/agents/structured_output.py)。当前兼容模型服务已实测支持 function calling，不支持原生 json_schema；运行配置必须使用支持结构化工具调用的模型。模型返回自由文本、错误字段或多个规划调用时，校验并有限重试，失败时不执行任务。

源码归属及各参考项目许可证仍待逐项核实，本仓库不据此声明新的开源许可证。OSM 数据须遵守 OpenStreetMap 署名与 ODbL 要求，见 [OpenStreetMap copyright](https://www.openstreetmap.org/copyright)；参考资料的许可不能自动视为本项目源码许可。
