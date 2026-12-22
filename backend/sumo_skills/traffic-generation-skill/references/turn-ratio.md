# 交叉口转向比例参数说明

操作键 `turn_ratio`。

需要入口流量和转向比例两个文件。转向按真实有向connection核对，每入口每时段比例和必须为1。比例不是车辆数量，入口数据不可缺少。

按内容区分入口流量和转向关系。单份出错只补对应文件。核对时段、入口方向、合法连接及比例，不擅自补齐概率。更换路网后重新检查引用的道路及连接，核验实际分配的结果。

输入角色 inflows 对应 source_edge、begin、end 及 vehicle_count 或 rate_vph。turns 对应 from_edge、to_edge、begin、end、probability。时间用仿真秒，概率用 0 到 1 的小数。

格式示例见[inflows.csv](../assets/inflows.csv)、[turns.csv](../assets/turns.csv)。使用前替换示例数据和路网相关标识。
