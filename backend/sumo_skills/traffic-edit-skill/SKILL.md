---
name: traffic-edit-skill
description: 将已确认的追加车辆、追加OD、整体或局部缩放、车型分配、避让道路操作发布为新版车流。
metadata:
  version: "1.0.0"
---

由现有任务队列调用 builtin:traffic-edit-skill。提交与执行均检查路网和源车流版本。
按操作保留无关车辆、路线和时刻。临时结果通过车型权限、路线及 SUMO 加载检查后独占写入新文件。
