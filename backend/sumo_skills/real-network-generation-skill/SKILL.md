---
name: real-network-generation-skill
description: 使用 OpenStreetMap 道路数据生成 SUMO 真实路网，输出 OSM、NET 和元数据。
metadata:
  version: "1.0.0"
---

## 执行契约

六种模式的输入、文件要求和范围语义见 [区域输入说明](references/area-modes.md)。`assets/` 提供 OD 和边界模板；由应用上传解析后将已校验的范围传给技能。

本文说明技能流程、输入输出与约束。应用由 `SkillRuntime` 调用受控入口 `builtin:real-network-generation-skill`，执行已注册的实现；不会把 Markdown 当作 shell 或 Python 代码运行。

参数使用 `backend.skill_runtime.models.RealNetworkParameters`，禁止未知字段。数值参数必须为 JSON 数值，拒绝布尔值和数值字符串；`include_pedestrians` 必须为 JSON 布尔值，不转换 `"false"` 等文本。

- `area_mode: place_area`：提供 `location`，使用 Nominatim 返回的区域外包矩形；多候选需补充详细地点，不额外收集半径。确认时保存解析后的 bbox，执行重用同一范围。
- `area_mode: coordinate_radius`：提供 `center_lon`、`center_lat`、`radius_km`。
- `area_mode: bbox`：提供 `bbox: [west, south, east, north]`。
- `area_mode: polygon / od_extent / taz_extent`：仅接收服务端解析后的 `bbox`，可附 `upload_id`、`zone_ids` 来源信息，不接收文件系统路径。文件几何和分区的外包矩形不表示精确裁剪。
- 半径必须大于 0；应用不设置面积或半径上限。经纬度必须合法，不支持跨日期变更线或跨极点。远端服务资源配额、执行时间和本机内存仍会影响大范围任务。
- `vehicle_classes` 默认 `[passenger]`，仅支持 passenger、bus、truck、bicycle、pedestrian。
- `tls_type` 仅 static/actuated，默认 static。
- `include_pedestrians` 默认 false，启用时添加 `--sidewalks.guess`，同时保留 pedestrian 类道路。
- 仅真实路网默认自动准备背景，不是用户参数。初次下载包含道路、建筑、绿地、水域等要素的OSM；道路转换和校验后，用同一OSM和最终NET执行polyconvert并验证共同加载，完成本地背景转换后任务才结束。不保留背景缓存或第二次背景HTTP下载；背景失败保留合格道路并明确提示，原因记录在终端、日志和manifest。简化路网及其编辑版本不下载背景。
- `network_name` 为可选的参数/摘要名称，不接受路径、扩展名或 Windows 保留设备名；产物文件前缀固定为 real_network。

草稿可缺少区域条件，通过 `required_missing()` 获取待补字段。执行时必须完整校验。

## 调用

`await SkillRuntime(skill_root).invoke("real-network-generation-skill", parameters, output_dir)`

`output_dir` 由调用端分配，不属于模型参数。默认调用使用全新或空目录，独占占位文件阻止并发复用。显式自定义目录允许无关文件，调用端必须传 `manifest_name="manifest_<时间戳>.json", allow_existing_output=True`，已有产物不得覆盖。失败目录保留用于诊断，重试使用新时间戳。

CLI（从项目根目录执行）：

```console
python backend/sumo_skills/real-network-generation-skill/scripts/generate.py --parameters parameters.json --output-dir outputs/example
```

参数 JSON 示例：

```json
{"area_mode":"coordinate_radius","center_lon":116.397,"center_lat":39.908,"radius_km":0.5}
```

成功时 stdout 输出 JSON，进度与错误写 stderr；失败返回非零状态，不输出伪成功结果。

## 运行与产物

依赖现有 Python httpx、pydantic、PyYAML 和 SUMO netconvert、polyconvert 及安装目录中的 osmPolyconvert.typ.xml。无需 matplotlib 或个人 skill 目录。

netconvert 仅从显式 `netconvert_binary` 路径、`sumo_home` 配置、PATH 或 SUMO_HOME 发现；不猜测机器安装目录。显式 `sumo_home` 优先于 PATH。

流程：Nominatim 地理编码（仅地点模式）→ OSM 下载与服务切换 → OSM node/way 验证 → 无 shell 的 netconvert（保留街道名和原始 ID）→ 保留中文名与别名 → 备份原始转换文件 → 连接修复和最大弱连通子网提取 → 结构检查、SUMO 加载和严格 duarouter 探测。

共享 `network_processing.condition_network` 只处理有依据的连接补丁及无效车道引用，不通过虚构道路桥接地理区域。提取按显式车道连接和通行权限计算，详细的保留/移除 Edge ID、原始内容摘要、备份和处理历史继续保存在后台及 manifest。规则网格和编辑版本调用同一处理模块，但关闭额外子网提取，避免改变用户明确的网格或编辑范围。界面不展示“待检查”徽标和自动质量提示。
验证报告 `validation.status` 区分 `pass / advisory / review_required / fail`。结构、车型权限或实际 SUMO 加载失败会阻止发布。局部通行限制记为 `advisory`。路网分离、缺少有效路线或探测不完整时需复核。`validated: true` 表示强制结构/加载门槛通过，不表示所有诊断通过。固定种子 42，最多 24 条 OD，不忽略错误或修复路径；命令、实际日志和报告均存入 manifest，验证临时文件自动清理。这些检查不证明现实道路或交通行为保真。

小范围（bbox 的经纬度跨度乘积不超过 0.01 平方度）优先使用 OSM 标准 map API；失败后使用 Overpass。更大范围直接使用 Overpass，不因面积拒绝输入。这个阈值只选择数据服务，不是下载范围上限。Overpass 使用 overpass-api.de 和参考项目使用的 private.coffee，最多三轮；先尝试各服务，再等待 2 秒、4 秒开始下一轮。429 尊重 Retry-After；确定的数据库缺失错误和不可重试的 HTTP 错误停止重复请求该服务。查询 timeout 小于 HTTP 读取 timeout，不声明固定 32 MiB 查询内存。HTTP 200 HTML 错误页会记录实际服务端原因，并在 XML 安全检查前识别，不会启用 DTD 或把错误页交给 netconvert。应用不再设置 OSM/NET 文件体积硬上限；整个技能仍受总超时、取消和可用内存约束。

manifest 用 download_source（osm_map/overpass）、download_endpoint 记录实际来源；只有真实使用 Overpass 时 overpass_endpoint 才非空。下载、转换、校验失败按阶段区分，详细异常输出到 Loguru 终端日志。

- `real_network_<年月日_时分秒_微秒>.osm.xml`
- `real_network_<年月日_时分秒_微秒>.net.xml`
- `real_network_<年月日_时分秒_微秒>.poly.xml`：用同一份OSM自动转换，经SUMO共同加载校验后发布；没有支持要素时保留合法空文件。背景失败保留合格道路并提示，不能宣称背景生成成功。
- 同一份 OSM 含可用行政区边界时，另存 `zones_<时间戳>.taz.xml`、`.geojson`、`.zip`（Shapefile）和 `.csv`（编号与名称）。按最终路网的乘用车道路中点归区，分别筛选能抵达最大强连通分量的起点和从该分量可达的终点。分区失败只记录诊断，保留合格路网。
- `manifest.json`：参数、bbox、节点/边/信号灯数量、SUMO/技能版本、来源、署名以及 `conversion_log`。仅在可行驶路网校验通过后标记 `validated: true`。metadata/log 两个逻辑产物都由 manifest 提供，HTTP 日志下载会提取转换日志文本。

作业输出位于 `outputs/<安全用户标识>__<归属摘要>/<session_id>/output_<时间后缀>/`，目录和文件时间后缀一致，使用 Asia/Shanghai。成功后移除执行占位文件，保留 OSM、NET、manifest；背景验证成功后附加 POLY。作业执行器补充任务 ID、归属、最终状态及错误。旧目录需通过显式迁移工具转换，不在运行时回退。

提供总超时、HTTP 超时和 asyncio 取消。取消或超时会回收 netconvert 子进程；中间文件保留，不能作为成功产物使用。

OSM 数据署名：© OpenStreetMap contributors，https://www.openstreetmap.org/copyright 。公开展示衍生数据时应保留署名并遵循 ODbL。
