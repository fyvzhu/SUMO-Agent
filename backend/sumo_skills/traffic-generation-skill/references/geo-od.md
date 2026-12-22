# 经纬度 OD 数据参数说明

操作键 `geo_od`。

上传UTF-8 OD CSV。逐车depart与聚合begin/end/vehicle_count不混用。默认WGS84，需要正确投影；local_xy须明确说明。无法吸附或不可达不丢记录。

先核对源路网投影和坐标含义。逐车出发与聚合流量存在冲突时请求用户澄清。坐标吸附失败时保留原始记录并定位投影、允许车型或吸附距离问题，避免擅自扩大搜索范围。核对有效出行和最终生成量。

输入角色 od_data。坐标列为 origin_lon、origin_lat、destination_lon、destination_lat。逐车记录用 depart 表示出发秒数，聚合记录用 begin、end、vehicle_count。坐标系由 crs 指定，核对 max_snap_distance_m 与 scale。

格式示例见[od.csv](../assets/od.csv)。使用前替换示例数据和路网相关标识。
