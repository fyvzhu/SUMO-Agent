# 信号控制服务联调记录

2026-12-24 的浏览器测试调用了真实大模型，MyLight 接口由 `tests/mylight_service.py` 在本机模拟。指标、信号时序及服务端运行时间来自测试夹具，仅用于检查交互、数据处理、报告与回放链路。请勿据此评价算法效果或远程服务器性能。

- [四类交互记录](browser-cases.json) 保留各场景最后一次成功联调的输入、回复、操作和状态。4×4 的完整参数用例覆盖分段报告改版，5×5 的多轮澄清、4×4 的挂起恢复和深圳 29 的取消记录来自此前的服务联调批次。已去掉会话标识和本地运行信息。
- [PDF](report.pdf) 和 [Markdown](report.md) 是在最新 4×4 完整参数用例上，以同一份数据复测报告核验规则后生成的版本。与浏览器当次回复的措辞可能不同。[实验记录](experiment.json) 保留了此次复测的独立聊天摘要、正文和逐轮结果。另附[汇总指标](metrics_summary.csv)和[逐轮指标](metrics_by_seed.csv)。
- `replay/` 保存该用例的回放配置和时序。路网与车流属于外部输入，未随结果分发。使用时将 Unicorn 的 grid_network_4_4 原始路网和车流文件分别以 `network.net.xml` 和 `traffic.rou.xml` 放入该目录，文件摘要应与实验记录一致。
- [专项回归结果](verification.json) 来自提交前的隔离 MySQL 测试和前端组件测试。后端在项目虚拟环境下运行以下命令，前端使用 Node 内置测试运行器。

```powershell
python tests/run_isolated_mysql_suite.py test_signal_experiment test_signal_jobs test_api.ApiTests.test_openapi_contains_only_current_api_and_no_avatar
node --test --test-name-pattern="remote evaluation" tests/frontend_upload_regression.mjs
```
