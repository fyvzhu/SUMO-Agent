# SUMO Agent 实验

在仓库根目录用项目虚拟环境执行。实验使用真实模型 API、FastAPI 的 ASGI 接口、任务队列和实际业务实现。每个批次新建仅绑定本机的临时 MySQL 容器，结束时回收。每次尝试使用新的 user_id 和会话。无需启动第二个前端或占用 8000 端口。这里不测浏览器渲染。

## 准备和运行

1. 本机应有 SUMO、Docker、mysql:8.4 镜像和项目 Python 环境。应用和实验共用根目录的 `requirements.txt`。需要安装时在根目录执行 `uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt`。检查 Docker 可用性，镜像缺失时执行 `docker pull mysql:8.4`。
2. 根目录 .env 提供 LLM_MODEL、API 地址与密钥。进程环境同名变量优先。实验配置不存密钥。每次启动读取一次配置，切换模型请新开批次。
3. 在启动真实调用之前先用 --dry-run 校验。真实运行会消耗 API 额度。E6 还会上传指定路网和车流，需已有可用的 MyLight 服务与 SSH 转发，实验进程不管理隧道。请只选允许上传的数据。

```powershell
.\.venv\Scripts\python.exe -m experiments.ex01_task_execution.run --dry-run
.\.venv\Scripts\python.exe -m experiments.ex01_task_execution.run --ids E1_001
.\.venv\Scripts\python.exe -m experiments.ex02_clarification.run --ids E2_001 --variant adaptive
.\.venv\Scripts\python.exe -m experiments.ex06_signal_control.run --ids E6_001
```

可用 --files、--tags、--ids、--variant 传入多个空格分隔的值。组内任选，组间同时满足。--repeats 与 --concurrency 覆盖 config.yaml。默认串行，E6 固定串行且每种策略仅一次。random_seed 只决定调度顺序，模型温度为 0，仍可能出现差异。

## 八组实验

|目录|操作和对照|判断依据|
|---|---|---|
|ex01_task_execution|原生 function_calling 与 full 处理相同任务|产物、查询结果、耗时、Token。原生对照共用业务工具、校验、授权、模型与数据，不加载 Skill 正文和 Deep Agents 规划循环|
|ex02_clarification|完整输入 complete_input、不给补答 no_ask、指令要求先澄清 forced、自主 adaptive|必要字段、补答、重复询问、完成率。forced 是模型指令条件，实际是否执行由记录判定。不给补答时也记录模型发起的问题|
|ex03_skill_disclosure|all_skills 预载全部 SKILL.md、target 直接给定正确指南、progressive 按需读取|读取命中、额外指南数、Token、实际成功率。target 为已知目标的参考上界，缺少目标的咨询不进入该组|
|ex04_error_recovery|basic_feedback 精简工具报错反馈、no_verification 关闭修复结果标记、no_replan 禁用重规划、full|按 E04 至 E10 统计检出和最终结果，区分用户更正与自主恢复。安全校验与确认始终保留|
|ex05_intent_update|direct 直接提供最终需求，update 中途追加、修改、撤销或取消|最终文件、重新确认和提交次数，取消仅做事件检验|
|ex06_signal_control|同一场景、同一策略集、seed 42，每策略一次|逐车及排队记录独立复算、报告就绪、图表和回放配置。默认使用 Unicorn maps 的 grid_network_5_5 原始路网和需求。未重放整个 GUI|
|ex07_task_switching|continuous 连续执行、near 同领域查询、far 跨领域查询、multiple 连续插入|检查真实挂起、插入查询执行、任务 ID 与已填参数恢复及最终结果|
|ex08_reliability|固定表述重复 5 次，另测改写|原始表述单独算 pass^k 和 pass@k。改写各跑一次，单列分析|

以上为先导用例。真实路网示例默认禁用，避免意外下载。扩大样本前应冻结任务、输入文件、提示、模型、预算和重试策略。同模型、同场景、同预算配对比较。跨模型批次请分表报告。单例耗时包含排队，正式测时请用串行。成功率 Wilson 区间仅作描述，重复测量不满足独立假设，不能直接据此做显著性判断。多项机制同时变化时只能解释系统整体差异。

## 输出与复核

每个实验的 outputs/批次编号/ 下存放以下内容。该目录由 Git 忽略。

- manifest.json 和 cases.json 记录模型、版本、指纹、执行计划和用例快照。workspace 保存隔离输入。不要公开包含用户数据的目录。
- logs/experiment.log 与 logs/backend/app.log 分别记录进度和后端细节。raw/*.jsonl 保存对话、工具与事件，*.json 保存执行终态。finished 表示交互结束，判分请看 raw/attempts.csv。
- `metrics/summary.csv` 和 `metrics/summary.json` 保留完整指标，`report.md` 提供批次报告。
- `figures/` 同时输出综合图和单指标图。每张图保留 300 DPI PNG、SVG 与未舍入的 CSV，可用 MATLAB 读取。通用图包括成功率、中位耗时与平均 Token 用量。E6 另有四项交通指标、排队与累计到达曲线，E8 另有两条可靠性曲线。
- `tables/` 输出汇总、配对、按任务类型、用例、标签和错误类型分组的 CSV 与 300 DPI 三线表 PNG。E6 和 E8 有对应的策略表和可靠性表。表内 ↑ 表示越高越好，↓ 表示越低越好。粗体标出同一分组内有差异的最优值，并列最优一同加粗。缺测标为“—”。只有一个有效值或全部值相同时不加粗。
- 超过 24 行的表、逐时记录、失败及改写明细只保留 CSV。已有评分结果可直接用下方 `plot` 命令刷新图表，不会重新调用模型或仿真服务。
- 全量成功率分母为已结束记录。valid_rate 仅排除人工复核和基础设施异常。超时与检验失败计入失败。未完成的计划须在报告中单独列出。缺失用量留空。E8 只纳入有完整 n 次有效记录的任务，成功 c 次时两条曲线为 C(c,k)/C(n,k) 与 1−C(n−c,k)/C(n,k)。
- E6 的 ATT 和 AWT 取完成车辆的行程与等待秒数，AQL 使用非空 AQL 采样，completion 为每秒到达车辆数。并行策略的时长不能相加推算远程调用耗时。单种子结果只说明本场景。

```powershell
$run = '替换成实际批次编号'
.\.venv\Scripts\python.exe -m experiments.ex01_task_execution.evaluate --run-id $run
.\.venv\Scripts\python.exe -m experiments.ex01_task_execution.plot --run-id $run
.\.venv\Scripts\python.exe -m experiments.ex01_task_execution.run --ids E1_001 --resume $run
```

evaluate 和 plot 离线工作。resume 要求相同的执行参数、用例、输入和代码，跳过已有结果。中断前已确认或提交但未落盘的记录需要人工核实，避免重复提交远程作业。强制杀进程可能留下实验容器，可通过启动日志中的容器名核对。不要操作正式数据库。

## 可选外部对照

AgentSUMO 使用独立环境和不同的模型接口。仅对 E1 中已确认共同支持的 shared 用例导出盲测输入，外部结果单独列报。执行同一输入，记录真实模型、版本和从输入到结束的秒数，固定其他设置。不要把答案或本地结果传给对照系统。

```powershell
.\.venv\Scripts\python.exe -m experiments.ex01_task_execution.run --tags shared --variant full
.\.venv\Scripts\python.exe -m experiments.baselines.agentsumo export --run-id $run
.\.venv\Scripts\python.exe -m experiments.baselines.agentsumo evaluate --run-id $run
```

导出后由独立 AgentSUMO 对 agentsumo/编号-次数 下的 request.json 与原附件执行任务。将唯一最终路网放到对应 output 目录，在 request.json 同级写入 run.json。字段为 model、version、seconds、completed，最后一项为布尔值，失败也要记录。最后执行 evaluate，复用路网验收器输出 tables/agentsumo.csv。外部系统没有自动运行，不得将导出成功计作实验成功。

[用例编写指南](CASE_GUIDE.md)
