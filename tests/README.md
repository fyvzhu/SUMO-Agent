# SUMO Agent 测试

生产代码不得导入本目录。当前回归由 test_*.py 和 frontend_upload_regression.mjs 组成。历史对照实验脚本仅用于复现研究，不参与正式服务及常规回归。

- test_agent_loop.py 通过模型 API 替身验证真实工具选择范围、提交授权、重放、任务恢复、失败重试和旧会话迁移。替身只规定模型调用，不处理业务。
- test_upload_dialogue.py 和 test_demand_binding_api.py 验证多轮换文件、资源归属、实际车流生成、消息持久化和完成通知。
- test_network_operations_flow.py 以模型工具调用驱动真实 SUMO 编辑并校验差异。
- agent_live_smoke.py 使用配置的模型验证网格任务到确认请求，不连接业务库或提交任务。在根目录设置 PYTHONPATH 为项目路径后运行。
- test_runtime_independence.py 验证不含 tests 的生产代码副本。

## DeepAgents 回归与全链路测试

- [隔离数据库回归结果](results/latest/network_v2_mysql_result.json)
- [全链路核查报告](results/branch-matrix/verification.html) · [统计数据](results/branch-matrix/verification.json)
- [业务对话截图与记录](results/verified-dialogue/index.html) · [下载进度截图](results/download-progress.png)

克隆仓库后在浏览器中打开本地 HTML，点击场景查看各批次对话、截图和产物。报告覆盖 176 个分支场景、120 个广州大学城场景和 8 个补充场景。首测和后续复测分开统计，期间有代码修正。可在项目根目录运行 `.venv\Scripts\python.exe -B tests/verification_report.py` 离线重新核查已有记录。

## 完整回归

从项目根目录使用已有 `.venv`：

```powershell
$env:PYTHONUTF8='1'
.\.venv\Scripts\python.exe -B tests/run_isolated_mysql_suite.py
node --test tests/frontend_upload_regression.mjs
npm --prefix frontend run build
```

完整后端 runner 分配全新、唯一的 `sumo_agent_test_*` MySQL 库，不回退业务库，不清理业务数据。必须同时确认零失败、错误和跳过。直接运行 `run_tests.py` 未配置隔离库时会跳过数据库测试，不得称为完整验证。依赖沿用 `.venv` 和本机 SUMO，不能为恢复工作重复安装。

## 专项与联调

- `run_background_mysql.py`：独立数据库中的背景可靠性回归。
- `run_background_live.py`：小范围真实 OSM 下载、背景转换与原始 OSM 重放；需要公网服务，不保证整城可用。
- `run_calibration_validation.py --output tests/results/新目录`：原生完整一小时轻／中／重验证；可加 `--network 实际.net.xml`。保存计划／进入／完成／等待数量、速度、排队及延迟，未达目标返回非零。
- `run_operations_isolated.py`：隔离 API/Vite/MySQL 与真实模型联调。可加 `--sessions`、`--sidebar`、`--query-identity`、`--visualization`、`--traffic`；默认验证八类编辑。会调用已配置模型。
- `run_places_isolated.py`、`network_v2_live_e2e.py`：真实区域入口联调。只回收 runner 自己创建的服务，不能停止用户已有服务。
- `live_*.py`、`frontend_live_client.mjs`、`vite_*.config.mjs`：以上 runner 的当前依赖，不是默认单元测试入口。

- `run_place_repair_live.py --replay --only tiananmen university chancheng` 使用之前实测下载的 OSM，逐个重新生成 NET 和 POLY，校验背景要素数及加载结果。省略 `--replay` 时会访问公网。
- `probe_place_downloads.py` 用于单独诊断五个地名及当前配置的地图服务。
- `live_natural_workspace.py` 和 `live_native_map.py` 复用已运行的服务及独立测试身份。后者需要 Windows 交互桌面，加 `--same-directory` 验证同轮指定目录并请求提交的场景。
- `run_network_repair_api.py` 用隔离数据库联调目录、下载及终端和文件日志，需模型与地图服务。

隔离联调的截图、下载文件和种子写入 `tests/results/live/`。完整回归统计保存在 `tests/results/latest/network_v2_mysql_result.json`。

## 数据迁移

`test_identity_migration.py`、`test_resource_migration.py` 在唯一隔离子库验证预览无写入、归属检查、原文件与当前任务保留、失败回滚及幂等。正式入口在 `scripts/migrate_user_identity.py` 与 `scripts/migrate_resources.py`，默认只读预览；业务库写入必须先停本项目服务、备份并得到用户授权。不通过运行时双字段、旧参数或旧目录回退保持兼容。

## 结果边界

当前结果集中在 `tests/results/`，最终交接只引用本轮保留证据。加载成功不是完整时域拥堵、检测器拟合精度或 GPS 匹配精度的证明。随机等级按路网、车型及信号的实测结果确定；预算内未达到目标必须如实报告。
