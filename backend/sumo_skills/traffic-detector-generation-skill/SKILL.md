---
name: traffic-detector-generation-skill
description: 道路检测器流量，对已有SUMO路网生成车流并严格验证所有车辆和路线。
metadata:
  version: "1.0.0"
---

## 输入与职责

默认route_sampler：counts为edge_id/begin/end/count，或detector_id计数加位置映射。候选池可自动生成或上传/资源发送。逐真实观测窗拟合；拒绝重复车道计数。dfrouter使用原生分钟测量表，保留PKW乘用车/LKW货车；bus/bicycle使用route_sampler。当前仅路线层拟合和必要加载验证，不声称实际仿真计数已吻合。

`method=detector`。输入模型为 `backend.skill_runtime.traffic_models.TrafficParameters`；应用以资源ID收集文件，Worker解析为受控input_files。CLI由使用者明确提供source_file、source_sha256和input_files。输入角色：counts。

## 执行流程

校验源SHA256和输入 → 按本方法构造需求 → 调用本机SUMO工具 → 严格duarouter路由 → 核对数量、时间、车型、权限及连接 → SUMO读取所有路线验证 → 发布时间戳ROU与manifest。

不执行Markdown，不接受模型提供的任意服务器路径，不使用ignore-errors掩盖失败。用户确认由应用完成；取消/超时会终止子进程。旧路网不覆盖，失败不发布完整成功资源。

## 产物与调用

受控入口 `builtin:traffic-detector-generation-skill`，由SkillRuntime注册；不使用skill.yaml。`scripts/generate.py --parameters 参数.json --output-dir 新目录` 调用同一运行时，CLI及API实现不依赖tests。结果包含routes/metadata/log；实际数量、命令和输入摘要写入manifest。

详见[参数说明](references/inputs.md)，assets中的示例必须替换为实际覆盖范围和Edge/Lane编号后使用。
