# SUMO Agent 与 MyLight 联调约定

本文描述 SUMO Agent 已实现的 HTTP 客户端和 MyLight 服务需要满足的约定。MyLight 的训练、评测入口及权重留在服务端。可通过本地后端启动已部署的 MyLight HTTP 服务。

## 连接与职责

服务根地址配置在 SUMO Agent 根目录 `.env` 的 `MYLIGHT_BASE_URL`，例如端口转发后的 `http://127.0.0.1:18800`，或 HTTPS 根地址。不要附加 /v1、查询参数或凭据。配置 `MYLIGHT_API_KEY` 后，后端发送 Bearer 认证头。地址和密钥均不交给浏览器或模型。单次读写空闲超时沿用 HTTP_TIMEOUT_SECONDS，整个执行阶段以 MYLIGHT_TIMEOUT_SECONDS 为限，默认 7200 秒。

### SSH 自动转发

1. 先启动 AutoDL 实例，确认远端已部署 MyLight，配置监听 `127.0.0.1:8800`。自动启动使用远端的 python3、Bash、tmux（实测 3.2a）和项目虚拟环境。如果主机或 SSH 端口首次使用，请先通过可信渠道核对主机指纹，在本机运行 `ssh -F none -p <SSH端口> <用户名>@<SSH主机名>`，确认正确后保存到 `~/.ssh/known_hosts`，再用 `exit` 退出。主机密钥未知或不匹配时，后端拒绝登录。
2. 在本机根目录的 `.env` 中设置以下各项。主机名、端口、用户名分别取自 AutoDL 的 SSH 登录命令。将占位符替换为实际值。SSH 登录密码和 MyLight 服务的 API 密钥分别填写，仅保存在本机，避免分享此文件和截图。

```dotenv
MYLIGHT_BASE_URL=http://127.0.0.1:18800
MYLIGHT_API_KEY=<远端MyLight服务的密钥>
MYLIGHT_SSH_ENABLED=true
MYLIGHT_SSH_HOST=<SSH主机名>
MYLIGHT_SSH_PORT=<SSH端口>
MYLIGHT_SSH_USER=<SSH用户名>
MYLIGHT_SSH_PASSWORD='<SSH登录密码>'
MYLIGHT_REMOTE_HOST=127.0.0.1
MYLIGHT_REMOTE_PORT=8800
MYLIGHT_SSH_CONNECT_TIMEOUT=15

# 以下为已部署的 AutoDL 示例。自动启动默认关闭。
MYLIGHT_AUTO_START=true
MYLIGHT_REMOTE_PROJECT_DIR=/root/autodl-tmp/Unicorn-main
MYLIGHT_REMOTE_SUMO_ENV=/root/autodl-tmp/software/sumo-env.sh
```

3. 关闭同一端口上的手动隧道，启动一个后端工作进程。修改 `.env` 后重启后端使配置生效。Paramiko 仅监听 `MYLIGHT_BASE_URL` 中指定的本机 IPv4 回环地址和端口，转发至 SSH 服务器所见的 `MYLIGHT_REMOTE_HOST:MYLIGHT_REMOTE_PORT`。停止或热重载后端时会释放该进程的隧道。直接使用 HTTPS 时保留 `MYLIGHT_SSH_ENABLED=false`。
4. 查看终端或 `backend/log/app.log`。先显示“SSH 隧道建立成功”，随后检查 `GET /v1/algorithms`，校验成功才显示“信号控制服务连接成功”、耗时和可用算法。后端仅在首次检查时按需启动服务。手动命令可与后端并行使用。

### 启动与管理

配置文件只加载项目根目录的 `.env`，环境变量优先，`.env.example` 仅供参考。远端路径使用 Linux 绝对路径。无需加载环境脚本时可留空 `MYLIGHT_REMOTE_SUMO_ENV`。默认为关闭自动启动，仍可只转发已有服务。远端服务的密钥由 MyLight 自行加载，本地仅用 API Key 访问 HTTP。

启用自动启动需要 SSH 自动转发，目标为 SSH 主机的 `127.0.0.1`。本地启动时异步检查目标端口。已有监听就验证算法目录，鉴权失败、算法不足或状态不明均不会另启服务。确认连接被拒绝且没有专用会话时，创建 `mylight_service`，进入项目、加载 SUMO 环境并执行 `.venv/bin/python -B -m http_service.main`。提交后等待就绪最多 60 秒。首次信控请求会等待启动检查，其他功能可照常使用。

在本地项目根目录使用以下命令。

| 命令 | 用途 |
| --- | --- |
| `python -m backend.mylight_service status` | 检查会话、端口、HTTP 鉴权和可用算法 |
| `python -m backend.mylight_service start` | 启动或复用现有服务 |
| `python -m backend.mylight_service stop` | 向专用会话的唯一窗格发送 Ctrl+C，等待退出 |
| `python -m backend.mylight_service restart` | 确认停止且端口释放后重新启动 |
| `python -m backend.mylight_service logs` | 在终端查看远端 service.log 最近 100 行，经过脱敏 |

命令使用独立 SSH 连接，需要 HTTP 时自动分配临时回环端口。只允许停止由 SUMO Agent 创建并标记的单窗格会话，不要复用该会话训练模型。**停止或重启会中断正在执行的评测**，请自行确认任务已结束。普通 SSH 重连和业务请求不会重启服务。后端重启或 Uvicorn 热重载会进行新一轮启动检查。

本地后端退出仅关闭自己的连接，远端服务保留。正在运行的本地任务仍按原逻辑取消并尝试通知远端。AutoDL 关机后 tmux 会话也会结束。若本地后端先启动而实例尚未开机，开机后可手动执行 `start`。

SSH 认证失败时检查登录信息，HTTP 401 时检查 `MYLIGHT_API_KEY`。远程端口连接失败时检查 MyLight 进程及监听地址。端口被占用时，释放端口后可再次发起信号任务。网络中断后每轮最多尝试连接三次，耗尽后等下一次任务触发。密码和主机密钥错误不会自动重复登录，修正后请重启后端。检查失败不影响本地其他 SUMO 功能。

### 评测职责

SUMO Agent 负责收集用户输入、核对版本、确认上传、轮询、取消、结果核验、展示和离线回放。MyLight 的 http_service 负责按请求隔离工作目录、生成场景配置、调度评测、记录信号时序并打包。一个请求覆盖全部算法，算法间可并行，每种算法只执行一次仿真，统一使用随机种子 42。服务端应将该种子实际传入仿真和算法，直接导出本次时序。独立科研评测不受此接口约束。

外部场景始终以本次上传的文件为准。MyLight 可复用 maps/net_config_saver.py 中的 TraCI 读取方法，按交通灯 ID 和受控连接顺序建立 lane_links、action_space、valid_phase_list、邻接与车道属性，交给原有环境构造 movement、相位向量与掩码。注意一个 linkIndex 可能控制多条连接，不能按奇偶序号盲选相位。已知场景只有在路网、信号程序及控制路口范围都匹配时才能复用配置。深圳 29 和 55 共享路网，不能单凭文件名或路网摘要推断实验子集。外部场景默认按上传路网全部信号灯导出时序。若需区别特定实验子集，应由服务明确提供实验定义。不得用默认生成器替换上传的车流。模型维度不兼容时返回明确错误。

## 1. 获取算法

`GET /v1/algorithms` 返回如下 JSON。服务仅发布可公开的字段，权重不可用时禁用或省略对应条目。示例仅说明格式。

```json
{"algorithms":[
  {"id":"fixed_time","name":"固定配时","kind":"rule","enabled":true},
  {"id":"unicorn","name":"Unicorn","kind":"rl","enabled":true}
]}
```

ID 全局稳定，符合 `[a-z][a-z0-9_]{0,47}`，保留 all 和 recommend。名称为 1 至 60 个中英文字母、数字、空格或 ._()+（）- 字符。kind 取 rule 或 rl。至少两项启用才能发起对比。客户端按展示时的顺序解析编号，确认后再次核对 ID 可用性。

## 2. 提交评测

`POST /v1/evaluations` 使用 multipart/form-data。Idempotency-Key 是本次请求的唯一标识，网络重试复用相同标识。服务必须对相同调用方和标识返回同一个 job_id，避免重复运行。用户和会话编号保留在本地。

| 字段 | 类型 | 内容 |
|---|---|---|
| network | 文件 | network.net.xml |
| routes | 文件 | traffic.rou.xml，保留原车流字节及其定义方式 |
| stops | 可选文件 | stops.add.xml，公交站点 |
| parameters | UTF-8 JSON 文本 | 下方示例 |

```json
{
  "scene_mode":"external",
  "algorithms":["fixed_time","unicorn"],
  "seeds":[42],
  "begin":0,"end":3600,"replay_seed":42,"export_tls":true
}
```

返回 202 和 `{"job_id":"eval_123","status":"queued"}`。job_id 只含英文字母、数字、下划线、短横线，最长 96 字符。用户无需提供配置 JSON、地图目录名或 .sumocfg。背景多边形仅供本地显示。

## 3. 进度和取消

- `GET /v1/evaluations/{job_id}` 返回 `{"status":"running"}`。状态依次为 queued、running、succeeded，失败或取消使用 failed、cancelled。失败时附 code，可用 scene_incompatible、invalid_demand、algorithm_unavailable。成功表示结果包已就绪。
- `GET /v1/evaluations/{job_id}/events?after=0` 返回游标之后的全部公开事件，升序排列。无事件时 events 为空且 next_seq 保持请求游标。按算法报告进度，total 固定为 1，completed 从 0 变为 1。message 是简短单行中文，只写可公开的阶段描述，不含路径、认证信息和异常栈。
- `DELETE /v1/evaluations/{job_id}` 幂等停止评测及其子进程，成功返回 2xx。服务应有独立的超时回收机制，处理断线或服务重启。

```json
{"events":[{"seq":1,"kind":"seed_completed","algorithm_id":"unicorn","seed":42,
  "completed":1,"total":1,"message":"Unicorn 已完成评测。"}],"next_seq":1}
```

## 4. 下载结果

`GET /v1/evaluations/{job_id}/results` 返回 application/zip。文件集如下，每种算法一个同名目录。当前约定下载和解压总量各不超过 1 GiB，单份 JSON 不超过 4 MiB。

```text
manifest.json
scenario/network.net.xml
scenario/traffic.rou.xml
scenario/stops.add.xml          仅在提交了 stops 时返回
<id>/metrics.json
<id>/traffic.csv
<id>/trip.csv
<id>/seed_42/<id>.tls.add.xml
<id>/seed_42/<id>.sumocfg
```

manifest.json 示例中 elapsed_seconds 是可选的服务端实测秒数，分别记录各算法本次实际运行时间。并行执行时各项时间不可相加作为总耗时。

```json
{"job_id":"eval_123","algorithms":["fixed_time","unicorn"],"begin":0,"end":3600,
 "replay_seed":42,"sumo_version":"1.26.0","elapsed_seconds":{"fixed_time":12.5,"unicorn":31.7}}
```

metrics.json 沿用 evaluation_metrics.py 的 EvaluationReport 输出，保留原始指标和 CSV。每种算法的 episodes 数组必须恰好包含一条 seed 为 42 的记录。以下为单条记录示例。

```json
{"seed":42,"simulation_seconds":3600.0,"completed_vehicles":1800,
 "ATT":80.2,"AWT":16.8,"AQL":4.5,"Trip Completion Rate":0.5}
```

完成率以辆/秒表示，AQL 单位为辆/交叉口。无到达车辆时 ATT、AWT、Trip Delay 视为缺测。AQL 缺测用 null。客户端拒绝额外轮次、不同种子和不匹配的回放目录。客户端记录的 timing.total_seconds 从开始上传到 ZIP 落盘，分为 submit_seconds、wait_seconds（含排队、进度处理和轮询延迟）、download_seconds。算法发现、准备输入、解压核验、制图和报告耗时均不包含在内。algorithm_seconds 只使用服务端返回的实测值。

## 5. 回放和联调验收

服务必须保存种子 42 本次评测的实际场景和全部灯态。scenario 里的文件须与上传文件逐字节相同。TLS 文件以 additional 为根，每个控制器一个静态 tlLogic，offset 为 0，从评测起点开始顺序记录实际状态，包含过渡灯态和最后一段，各段 duration 总和等于 end 减 begin。客户端按本地文件名、时间窗与种子重建 .sumocfg，为实际灯态分配独立程序 ID，避免加载服务端路径或输出指令。

联调时先用一份网格和一份真实路网，核对每种策略的单次指标与原始 metrics.json，检查按编号多选、修改、重复提交和取消，核对未提供过的地图名称能进入 external 流程。使用相同 SUMO 版本、输入和随机种子逐步比对服务端记录及本地回放的每个控制器状态、切换时刻、末相位、车辆到达和等待数据。仅加载文件成功不足以证明控制过程一致。正式运行不在本地重复评测。
