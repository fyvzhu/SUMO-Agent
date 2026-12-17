# 指定起终点（Edge ID）参数说明

单组提供origin、destination（明确方向Edge ID或唯一道路名），车辆总数 vehicle_count 和小时流率 rate_vph 必须且只能提供一项。起终点模式不收集轻中重或发车方式。可选 via_edge_ids，按给定顺序途经。缺参追问，多方向名称不取第一条。

多组 Edge OD 使用 UTF-8 CSV，每行一组。起终点使用当前路网中有方向的 Edge ID，不能填写路口编号或车道编号。以下示例对应 3×3 简化路网。

```csv
origin_edge,destination_edge,begin,end,vehicle_count
bottom0A0,C2top2,0,120,4
left1A1,C1right1,60,180,3
```

`begin` 和 `end` 以仿真秒计，可同时省略，沿用任务时段（默认 0–3600 秒）。文件中指定时段时，以各行时段为准。每行填写正整数 `vehicle_count` 或正数 `rate_vph`（辆/小时）。两列同时存在时，每行只填一列。所有组使用同一车型，允许时段重叠，按开始时间排序。每组独立生成 SUMO flow，最终合为一个车流文件。

应用通过 inputs.edge_od 绑定会话内资源编号。CLI 使用 input_files.edge_od 指定 CSV。默认 vehicle_class=passenger、seed=42。

字段全集和类型见TrafficRequest/TrafficParameters。应用会先收集方式、路网、必需参数/文件，再展示确认摘要；完整输入不重复追问。修改源版本或参数后必须重新确认。输入只在相同用户和Session复用。

本机工具约束：routeSampler需要NumPy；dfrouter Time为分钟、速度km/h；tracemapper.py是小写文件名且原生输出route定义，执行器补对应vehicle。结果未经过完整时域交通仿真，不将加载通过当成拥堵、拟合或匹配精度保证。

操作示例见项目md文档/教程.md。模板是格式样例，不是真实测量数据。
