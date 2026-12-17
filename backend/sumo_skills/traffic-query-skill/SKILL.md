---
name: traffic-query-skill
description: 基于当前会话的路网和计划车流查询数量、车型、时间、OD、道路、单车路线及路口转向。
metadata:
  version: "1.0.0"
---

由 SkillRegistry 调用只读入口 builtin:traffic-query-skill。服务器按归属解析两个输入并核验版本。
结果含文字和自动选择的图表数据。统计以计划发车时间及明确路线为准，不能解释为实际通行或拥堵。
