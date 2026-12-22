# 道路检测器流量参数说明

操作键 `detector`。

默认route_sampler：counts为edge_id/begin/end/count，或detector_id计数加位置映射。候选池可自动生成或上传/资源发送。逐真实观测窗拟合；拒绝重复车道计数。dfrouter使用原生分钟测量表，保留PKW乘用车/LKW货车；bus/bicycle使用route_sampler。当前仅路线层拟合和必要加载验证，不声称实际仿真计数已吻合。

区分逐道路计数和检测器编号计数。后者缺少位置映射时保留计数文件，只补所缺映射。检查计数与位置中的编号集合、车道和时段。换路网后重新核验映射和候选路线，不能把检测器记录条数当成车辆总数。

counts 记录观测，detectors 为 detector_id、edge_id、lane_id、pos_m 或 detectorDefinition XML，route_pool 为可选的 .rou.xml。route_sampler 使用仿真秒。dfrouter 必须有检测器映射，使用分号分隔的 Detector、Time、qPKW、qLKW、vPKW、vLKW，Time 单位为分钟，速度单位为 km/h。

格式示例见[counts.csv](../assets/counts.csv)、[detectors.csv](../assets/detectors.csv)、[dfrouter_counts.csv](../assets/dfrouter_counts.csv)。使用前替换示例数据和路网相关标识。
