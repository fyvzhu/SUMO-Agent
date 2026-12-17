---
name: traffic-od-pair-generation-skill
description: 指定起终点（Edge ID），支持单组和多组 CSV，对已有SUMO路网生成车流并严格验证所有车辆和路线。
metadata:
  version: "1.0.0"
---

## 输入与职责

单组提供origin、destination（明确方向Edge ID或唯一道路名），车辆总数 vehicle_count 和小时流率 rate_vph 必须且只能提供一项。起终点模式不收集轻中重或发车方式。可选 via_edge_ids，按给定顺序途经。缺参追问，多方向名称不取第一条。

`method=od_pair`。输入模型为 `backend.skill_runtime.traffic_models.TrafficParameters`；应用以资源ID收集文件，Worker解析为受控input_files。CLI由使用者明确提供source_file、source_sha256和input_files。单组无需文件。多组使用 edge_od 角色上传 [CSV](assets/edge_od.csv)，按行指定时段、数量或流率，不与单组字段混用。

## 执行流程

校验源SHA256和输入 → 写入 SUMO flow 的 number 或 vehsPerHour → 调用本机SUMO工具 → duarouter 展开逐车路线 → 核对数量、时间、车型、权限及连接 → SUMO读取所有路线验证 → 发布时间戳ROU与manifest。

不执行Markdown，不接受模型提供的任意服务器路径，不使用ignore-errors掩盖失败。用户确认由应用完成；取消/超时会终止子进程。旧路网不覆盖，失败不发布完整成功资源。

## 产物与调用

受控入口 `builtin:traffic-od-pair-generation-skill`，由SkillRuntime注册；不使用skill.yaml。`scripts/generate.py --parameters 参数.json --output-dir 新目录` 调用同一运行时，CLI及API实现不依赖tests。结果包含routes/metadata/log；实际数量、命令和输入摘要写入manifest。

详见[参数说明](references/inputs.md)，assets中的示例必须替换为实际覆盖范围和Edge/Lane编号后使用。
