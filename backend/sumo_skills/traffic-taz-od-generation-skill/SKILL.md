---
name: traffic-taz-od-generation-skill
description: 交通分区 OD 矩阵，对已有SUMO路网生成车流并严格验证所有车辆和路线。
metadata:
  version: "1.0.0"
---

## 输入与职责

zones文件为TAZ XML或具有唯一分区ID的GeoJSON/完整Shapefile ZIP；另提供OD矩阵CSV或tazRelation XML。保留前导零，检查源汇、权重和映射，不能只使用总bbox。

`method=taz_od`。输入模型为 `backend.skill_runtime.traffic_models.TrafficParameters`；应用以资源ID收集文件，Worker解析为受控input_files。CLI由使用者明确提供source_file、source_sha256和input_files。输入角色：zones, od_matrix。

在应用中，乘用车需求可使用本会话当前真实路网附带的自动行政分区。优先采用用户提供的分区。自动分区需核对原路网 ID、文件摘要和矩阵分区编号。缺少可用分区时按原流程收集文件。CLI 仍显式提供两种输入。

## 执行流程

校验源SHA256和输入 → 按本方法构造需求 → 调用本机SUMO工具 → 严格duarouter路由 → 核对数量、时间、车型、权限及连接 → SUMO读取所有路线验证 → 发布时间戳ROU与manifest。

不执行Markdown，不接受模型提供的任意服务器路径，不使用ignore-errors掩盖失败。用户确认由应用完成；取消/超时会终止子进程。旧路网不覆盖，失败不发布完整成功资源。

## 产物与调用

受控入口 `builtin:traffic-taz-od-generation-skill`，由SkillRuntime注册；不使用skill.yaml。`scripts/generate.py --parameters 参数.json --output-dir 新目录` 调用同一运行时，CLI及API实现不依赖tests。结果包含routes/metadata/log；实际数量、命令和输入摘要写入manifest。

详见[参数说明](references/inputs.md)，assets中的示例必须替换为实际覆盖范围和Edge/Lane编号后使用。
