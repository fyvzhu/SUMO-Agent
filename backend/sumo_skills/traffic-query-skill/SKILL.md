---
name: traffic-query-skill
description: 基于当前会话的路网和计划车流查询车辆总数、车型、时间、OD、道路、单车路线及路口转向。
metadata:
  version: "2.0.0"
---

由 SkillRegistry 调用只读入口 builtin:traffic-query-skill。服务器按归属解析两个输入并核验版本。
必须指定 operation。文件匹配校验独立执行，不会默认触发查询。

- vehicle_total 返回计划车辆总数、最早和最晚发车时间、途经车辆最多的路段及热力图。同车重复经过同一路段只计一次。
- vehicle_types 分别按车辆类别和车型编号统计种数、数量和占比。
- time_distribution 按时间段统计计划发车量及高峰。
- od_distribution 统计起点、终点及 OD 组合总数，展示车辆最多的前十组。
- edge_usage、vehicle_route 和 turn_ratio 分别查询指定道路、车辆路径和路口转向。

结果含文字和自动选择的图表数据。统计以计划发车时间及明确路线为准，不能解释为实际通行或拥堵。
