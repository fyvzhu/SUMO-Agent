---
name: traffic-random-generation-skill
description: 随机车流，对已有SUMO路网生成车流并严格验证所有车辆和路线。
metadata:
  version: "1.0.0"
---

## 输入与职责

选择traffic_level=light/medium/heavy即可，默认0–3600秒、passenger、seed42、边界随机和泊松发车。根据有效车道公里与边界车道数初始化，原生 SUMO 递增试跑并细化区间，按需换种子复测。结合实测在网车辆数、单位时间行驶总里程、速度、停驶、队列选择流率。缓存绑定路网内容（包含信号配置）、车型、SUMO版本、种子及路线池；每次实际输出仍完整试跑核验。未达目标进行有限反馈调整，仍未达到则如实报告，不保证任意路网都能达到目标。仅用泊松发车，vehicle_count表示时段内预计车辆数；rate_vph为平均小时需求，不能同时给总数。检查边界候选、权限与可达性，不回退全网随机。

`method=random`。输入模型为 `backend.skill_runtime.traffic_models.TrafficParameters`；应用以资源ID收集文件，Worker解析为受控input_files。CLI由使用者明确提供source_file、source_sha256和input_files。输入角色：无需文件。

## 执行流程

校验源SHA256和输入 → 标定或读取版本缓存 → 构造泊松需求 → 严格duarouter路由 → 用实际待发布车辆完整试跑并有限调整 → 核对数量、时间、车型、权限及连接 → SUMO读取所有路线验证 → 发布同一组已测量车辆的ROU与manifest。报告区分计划、已进入、已完成、仍运行、等待发车和末步尚未释放的车辆，并记录速度、排队、发车延迟与时间损失。没有有效观测时不宣称达到轻负载。

不执行Markdown，不接受模型提供的任意服务器路径，不使用ignore-errors掩盖失败。用户确认由应用完成；取消/超时会终止子进程。旧路网不覆盖，失败不发布完整成功资源。

## 产物与调用

受控入口 `builtin:traffic-random-generation-skill`，由SkillRuntime注册；不使用skill.yaml。`scripts/generate.py --parameters 参数.json --output-dir 新目录` 调用同一运行时，CLI及API实现不依赖tests。结果包含routes/metadata/log；实际数量、命令和输入摘要写入manifest。

详见[参数说明](references/inputs.md)，assets中的示例必须替换为实际覆盖范围和Edge/Lane编号后使用。
