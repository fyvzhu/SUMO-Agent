# 拓扑与方向

- set_oneway 指定 A 和 -A 中只留 A 时，edge_ids 包含两条，keep_edge_ids 只含 A。未知反向编号应先查证。
- set_connections 的 connections_json 逐项填写起止道路及车道下标。删除用 action=delete，新增用 add。
- add_edge 的 new_edge_json 中明确采用直线才写 geometry="straight"。双向与每方向车道数分别核对。
- crop 的 crop_edge_ids 表示保留集合。crop_bbox 是路网本地 XY 范围。拓扑变更需核对受影响的邻接道路和连接。
