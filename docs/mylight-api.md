# SUMO Agent 与 MyLight 联调约定

本文描述 SUMO Agent 已实现的 HTTP 客户端和 MyLight 服务需要满足的约定。MyLight 的训练、评测入口及权重留在服务端。当前 MyLight 源码目录中的评测脚本不能直接处理这些 HTTP 请求。

## 连接与职责

服务根地址配置在 SUMO Agent 根目录的 `MYLIGHT_BASE_URL`，例如端口转发后的 `http://127.0.0.1:8800`，或 HTTPS 根地址。不要附加 /v1、查询参数或凭据。配置 `MYLIGHT_API_KEY` 后，后端发送 Bearer 认证头。地址和密钥均不交给浏览器或模型。单次读写空闲超时沿用 HTTP_TIMEOUT_SECONDS，整个执行阶段以 MYLIGHT_TIMEOUT_SECONDS 为限，默认 7200 秒。

SUMO Agent 负责收集用户输入、核对版本、确认上传、轮询、取消、结果核验、展示和离线回放。MyLight 的 http_service 负责按请求隔离工作目录、生成场景配置、调度评测、记录信号时序并打包。一个请求覆盖全部算法，算法间可并行，每个算法内部按顺序评测。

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
  "seeds":[1000,1100,1200,1300,1400,1500,1600,1700,1800,1900],
  "begin":0,"end":3600,"replay_seed":1000,"export_tls":true
}
```

返回 202 和 `{"job_id":"eval_123","status":"queued"}`。job_id 只含英文字母、数字、下划线、短横线，最长 96 字符。用户无需提供配置 JSON、地图目录名或 .sumocfg。背景多边形仅供本地显示。

## 3. 进度和取消

- `GET /v1/evaluations/{job_id}` 返回 `{"status":"running"}`。状态依次为 queued、running、succeeded，失败或取消使用 failed、cancelled。失败时附 code，可用 scene_incompatible、invalid_demand、algorithm_unavailable。成功表示结果包已就绪。
- `GET /v1/evaluations/{job_id}/events?after=0` 返回游标之后的全部公开事件，升序排列。无事件时 events 为空且 next_seq 保持请求游标。完成轮数按算法单调递增。message 是简短单行中文，只写可公开的阶段描述，不含路径、认证信息和异常栈。
- `DELETE /v1/evaluations/{job_id}` 幂等停止评测及其子进程，成功返回 2xx。服务应有独立的超时回收机制，处理断线或服务重启。

```json
{"events":[{"seq":1,"kind":"seed_completed","algorithm_id":"unicorn","seed":1000,
  "completed":1,"total":10,"message":"Unicorn 已完成第1轮评测。"}],"next_seq":1}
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
<id>/seed_1000/<id>.tls.add.xml
<id>/seed_1000/<id>.sumocfg
```

manifest.json 示例中 elapsed_seconds 是可选的服务端实测秒数，按算法累计十轮的实际运行时间。并行执行时各项时间不可相加作为总耗时。

```json
{"job_id":"eval_123","algorithms":["fixed_time","unicorn"],"begin":0,"end":3600,
 "replay_seed":1000,"sumo_version":"1.26.0","elapsed_seconds":{"fixed_time":12.5,"unicorn":31.7}}
```

metrics.json 沿用 evaluation_metrics.py 的 EvaluationReport 输出，保留原始指标和 CSV。episodes 数组必须按所请求的十个种子排序。每轮至少包含以下字段。

```json
{"seed":1000,"simulation_seconds":3600.0,"completed_vehicles":1800,
 "ATT":80.2,"AWT":16.8,"AQL":4.5,"Trip Completion Rate":0.5}
```

完成率以辆/秒表示，AQL 单位为辆/交叉口。无完成车辆时 ATT、AWT 不计入跨种子汇总。AQL 缺测用 null。各指标按有效种子等权平均，使用总体标准差。客户端记录的 timing.total_seconds 从开始上传到 ZIP 落盘，分为 submit_seconds、wait_seconds（含排队、进度处理和轮询延迟）、download_seconds。算法发现、准备输入、解压核验、制图和报告耗时均不包含在内。algorithm_seconds 只使用服务端返回的实测值。

## 5. 回放和联调验收

服务必须在种子 1000 结束时立即保存实际场景和全部灯态，避免后续种子覆盖。scenario 里的文件须与上传文件逐字节相同。TLS 文件以 additional 为根，每个控制器一个静态 tlLogic，offset 为 0，从评测起点开始顺序记录实际状态，包含过渡灯态和最后一段，各段 duration 总和等于 end 减 begin。客户端按本地文件名、时间窗与种子重建 .sumocfg，为实际灯态分配独立程序 ID，避免加载服务端路径或输出指令。

联调时先用一份网格和一份真实路网，核对每一轮指标与原始 metrics.json，检查按编号多选、修改、重复提交和取消，核对未提供过的地图名称能进入 external 流程。使用相同 SUMO 版本、输入和随机种子逐步比对服务端记录及本地回放的每个控制器状态、切换时刻、末相位、车辆到达和等待数据。仅加载文件成功不足以证明控制过程一致。正式运行不在本地重复评测。
