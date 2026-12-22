---
name: network-query-skill
description: 读取已有路网，返回统计、道路、路口、车道、连接、版本差异或可视化。仅限需要了解已有路网信息，不提供路网生成或文件下载。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

仅表达查询意愿时先列出查询操作，缺路网也能说明支持的查询。收到单份路网后核验 source_network。只有 compare 需要第二份不同版本。已知查询内容、来源和参数就执行只读查询。

## 从用户问题定位查询

- “这张网有多少条道路”用 summary，先核实用户指的版本；“下载这张网”是取回文件，不要为了返回文件而创建查询。
- “中山路限速多少”先在指定版本定位道路，再查看详情。出现多组同名道路时，给出可区分的方向或位置，请用户选定。
- “新旧版本差了什么”核对两个不同资源并区分比较方向。只报告实际差异，不由车道数推断拥堵。

例如用户只给路名而已有唯一明确源网时，先用可用工具查名称，不要要求用户自己查内部编号。

## 执行契约

应用通过受控 `builtin:network-query-skill` 注册入口调用生产核心
`backend.infrastructure.sumo.network_query.NetworkCatalog`。Markdown 仅说明流程，
不作为代码执行。该技能不修改路网，不创建输出目录或仿真资源。普通查询不运行 SUMO；用户明确请求 validate 时在临时目录执行共享 SUMO 检查。

服务器根据当前用户已拥有的网络资源 ID 解析 NET 路径以及同源 OSM 路径。
公共查询参数不得传入文件系统路径；比较操作的另一网络也必须通过所属资源 ID 解析。
本地 CLI 的 source JSON 仅供受信任的服务器/本机操作者使用。

核心入口：`NetworkCatalog(path: Path, osm_path: Path | None = None)`。

- `summary()`：计数、原始文件 SHA-256、名称覆盖率及投影/经纬度能力。
- `search_roads(road_name=None, edge_ids=None, center_lon=None, center_lat=None, radius_m=None, limit=20, offset=0)`：道路名称、明确 ID 与地理半径取交集。
- `road_details(edge_ids)`：道路与车道明细、几何、名称证据、原始 XML 属性。
- `search_junctions(query=None, road_names=None, limit=20, offset=0)`：路口 ID/名称，或全部指定道路共同相交的路口。
- `lane_details(lane_ids)`：车道速度、长度、宽度、允许/禁止车型与几何。
- `connections(junction_id=None, edge_ids=None)`：保留 fromLane/toLane/via/dir/state 等连接属性。
- `compare(other_catalog)`：源摘要，以及道路、车道、路口、连接与投影的变化。

## 名称与选择规则

保留 `name:zh`、`name`、`alt_name`、`short_name`、`official_name`、`loc_name`、
`old_name`、`int_name`、`name:en` 及其他 `name:*` 标签；分号分隔的别名单独索引。
先精确匹配规范化名称/别名，再给出部分名称和相似拼写建议。规范化采用 Unicode NFKC、
大小写折叠与空白归一，不擅自翻译、去除“路/街”或推测拼音。

`search_roads` 返回 `edge_ids`（全部命中，不受分页截断）、`matches`（当前页）、
`total`、`exact`、`ambiguous`、`groups`、`limit` 和 `offset`。
每个 group 为 `{label, edge_ids}`，依名称与命中子图的连接分组；输出顺序固定。
同名但不连通的道路分组需要用户选择。模糊建议只要非空就始终 `exact=false`、
`ambiguous=true`，不能直接作为编辑目标。未知明确 ID 会拒绝整个请求，不能静默忽略。
无名称的抽象/grid 路网仍可按 ID、车道、连接与坐标查询。

NET 本身的名称属性/param 是名称证据。OSM 标签仅通过 NET 的明确 `origId`/`origID`、
`osm:way:id`、`osm_way_id` 或 `osmid` 元数据关联；普通 edge ID 即使形似 OSM way ID
也不构成关联证据。生成时保留当前 OSM 名称，编辑与可视化使用经过服务端核验的名称映射。
`apply_name_overlay({edge_id: {name, aliases, provenance}})` 仅接收可信当前映射；
不再从旧 NET 重建名称。公共查询不能提交该映射，也不会写回原文件。

## 几何与只读约束

道路速度/长度展示采用各车道最大值，完整车道数据保留原值；SUMO 速度 m/s 转 km/h。
`geometry_xy` 为网络坐标，`geometry_lonlat` 为可用时的经纬度。内部 edge 从普通道路列表
排除，但内部车道仍可显式查询。`allow=[]` 表示 XML 未显式列出 allow，须同时查看 disallow，
不应将其解释为“禁止所有车型”。

半径单位为米，中心经纬度与半径必须同时提供。使用网络原始米制 PROJ 声明与 netOffset，
计算点到整条折线所有线段（含各车道）的最短距离，不使用中点。缺少/无效投影、不可投影
坐标或缺少目标几何时明确失败；地理编码由应用负责，失败绝不退化为整条道路选择。
`pyproj` 为可选投影引擎：不可用时名称/ID/XY 查询仍可用，经纬度查询拒绝。
不依赖 pip sumolib。XML 在解析前通过 Expat 拒绝任何 DTD/实体声明，包含 UTF-16。

## 本地调用

从任意工作目录运行，source 与 parameters 均为 JSON 对象：

```console
python backend/sumo_skills/network-query-skill/scripts/query.py --source source.json --parameters query.json
```

source JSON：`{"net_path":"/trusted/network.net.xml","osm_path":"/trusted/source.osm.xml"}`。
查询 JSON：`{"operation":"roads","road_name":"中山路","limit":20,"offset":0}`。
operation 可为 `summary`、`search_roads`、`road_details`、`search_junctions`、`lane_details`、`connections`、`compare`、`visualize`、`validate`。
本机 compare 使用 `{"operation":"compare","other_source":{"net_path":"/trusted/other.net.xml"}}`。
成功 stdout 输出 JSON，错误 stderr 输出 JSON 并返回非零状态。不创建文件。

实现依据与限制见 [道路名称与来源说明](references/road-names.md)。

## 判断依据与异常恢复

查询前核实当前会话的源路网。比较时需要两个不同的路网，用户没有说清比较对象时只问缺少的角色。同名道路先查候选，具体道路与车道必须来自当前版本。只引用本轮或仍然有效的查询证据，查不到时说明缺口。

## 复核依据与纠错边界

- 单路口连接必须保留 junction_id。不要用全网总数描述某一个路口。多条连接可能共享同一对 Edge，按外部车道发起的连接记录统计，不把内部 via 后续连接重复计数。
- 精确编号填 edge_ids 或 lane_ids；保留 #、负号和车道后缀。中文道路名称用 road_name，禁止截掉前缀扩大匹配。道路与车道歧义时先查目录。
- 参数齐全用 run_query，无需确认。空结果应核实检索范围；不要擅自改成模糊搜索。
