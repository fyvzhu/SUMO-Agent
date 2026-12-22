# 交通分区 OD 矩阵参数说明

操作键 `taz_od`。

zones文件为TAZ XML或具有唯一分区ID的GeoJSON/完整Shapefile ZIP；另提供OD矩阵CSV或tazRelation XML。保留前导零，检查源汇、权重和映射，不能只使用总bbox。

先检查分区来源和矩阵的起终点编号集合。编号不匹配时指出缺失编号，允许只换矩阵或分区，另一份保留并重验。矩阵和分区各自通过格式检查后仍需验证两者与路网的关系。核对需求总量与输出车辆数。

角色 zones 提供分区，od_matrix 提供需求。矩阵列为 origin_zone、destination_zone、begin、end、vehicle_count。检查分区编号前导零。原始真实路网带可用自动分区且车型为乘用车时，可优先使用用户给出的分区，其次复用自动分区。来源变更后需复核。

格式示例见[matrix.csv](../assets/matrix.csv)、[zones.taz.xml](../assets/zones.taz.xml)。使用前替换示例数据和路网相关标识。
