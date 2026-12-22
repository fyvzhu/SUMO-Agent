# 指定起终点（Edge ID）参数说明

操作键 `od_pair`。

单组提供origin、destination（明确方向Edge ID或唯一道路名），车辆总数 vehicle_count 和小时流率 rate_vph 必须且只能提供一项。起终点模式不收集轻中重或发车方式。可选 via_edge_ids，按给定顺序途经。缺参追问，多方向名称不取第一条。

单组道路 OD 和多组表格二选一。文件不合格时定位行号和字段，保留所选路网。检查起终点方向、道路可达性和时段，分别处理总量和小时流率。切换路网后重新匹配道路。核对输入组数和实际生成量。

批量文件角色 edge_od。UTF-8 CSV 每行给出 origin_edge、destination_edge、begin、end，并在 vehicle_count 和 rate_vph 中选一项。时间单位为仿真秒，流率单位为辆/小时。批量表的各行自行指定时段，不再附加全局起终点或数量。

格式示例见[edge_od.csv](../assets/edge_od.csv)、[od-pair.example.json](../assets/od-pair.example.json)。使用前替换示例数据和路网相关标识。
