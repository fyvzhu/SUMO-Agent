---
name: traffic-geo-od-generation-skill
description: 经纬度 OD 数据，对已有SUMO路网生成车流并严格验证所有车辆和路线。
metadata:
  version: "1.0.0"
---

## 输入与职责

上传UTF-8 OD CSV。逐车depart与聚合begin/end/vehicle_count不混用。默认WGS84，需要正确投影；local_xy须明确说明。无法吸附或不可达不丢记录。

`method=geo_od`。输入模型为 `backend.skill_runtime.traffic_models.TrafficParameters`；应用以资源ID收集文件，Worker解析为受控input_files。CLI由使用者明确提供source_file、source_sha256和input_files。输入角色：od_data。

## 执行流程

校验源SHA256和输入 → 按本方法构造需求 → 调用本机SUMO工具 → 严格duarouter路由 → 核对数量、时间、车型、权限及连接 → SUMO读取所有路线验证 → 发布时间戳ROU与manifest。

不执行Markdown，不接受模型提供的任意服务器路径，不使用ignore-errors掩盖失败。用户确认由应用完成；取消/超时会终止子进程。旧路网不覆盖，失败不发布完整成功资源。

## 产物与调用

受控入口 `builtin:traffic-geo-od-generation-skill`，由SkillRuntime注册；不使用skill.yaml。`scripts/generate.py --parameters 参数.json --output-dir 新目录` 调用同一运行时，CLI及API实现不依赖tests。结果包含routes/metadata/log；实际数量、命令和输入摘要写入manifest。

详见[参数说明](references/inputs.md)，assets中的示例必须替换为实际覆盖范围和Edge/Lane编号后使用。
