---
name: real-network-generation-skill
description: 使用 OpenStreetMap 道路数据生成 SUMO 真实路网，输出 OSM、NET 和元数据。
---

## 执行契约

此文档仅描述能力，不作为可执行指令。受控入口为 `builtin:real-network-generation-skill`，由 `SkillRuntime` 直接调用。

参数使用 `backend.skill_runtime.models.RealNetworkParameters`，禁止未知字段。数值参数必须为 JSON 数值，拒绝布尔值和数值字符串；`include_pedestrians` 必须为 JSON 布尔值，不转换 `"false"` 等文本。

- `area_mode: place_radius`：提供 `location` 和 `radius_km`；多地点候选返回可读错误，需要明确地点。
- `area_mode: coordinate_radius`：提供 `center_lon`、`center_lat`、`radius_km`。
- `area_mode: bbox`：提供 `bbox: [west, south, east, north]`。
- 半径大于 0 且不超过 10 km；边界面积不超过 400 km²，不支持跨日期变更线或极点。
- `vehicle_classes` 默认 `[passenger]`，仅支持 passenger、bus、truck、bicycle、pedestrian。
- `tls_type` 仅 static/actuated，默认 static。
- `include_pedestrians` 默认 false，启用时添加 `--sidewalks.guess`，同时保留 pedestrian 类道路。
- `network_name` 为可选的参数/摘要名称，不接受路径、扩展名或 Windows 保留设备名；产物文件前缀固定为 real_network。

草稿可缺少区域条件，通过 `required_missing()` 获取待补字段。执行时必须完整校验。

## 调用

`await SkillRuntime(skill_root).invoke("real-network-generation-skill", parameters, output_dir)`

`output_dir` 由调用端分配，不属于模型参数。每次调用使用全新或空目录，独占占位文件阻止并发复用；已存在产物不会覆盖。失败目录保留用于诊断，重试使用新目录。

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

依赖现有 Python httpx、pydantic、PyYAML 和 SUMO netconvert，不需要 polyconvert、matplotlib 或个人 skill 目录。

netconvert 仅从显式 `netconvert_binary` 路径、`sumo_home` 配置、PATH 或 SUMO_HOME 发现；不猜测机器安装目录。显式 `sumo_home` 优先于 PATH。

流程：Nominatim 地理编码（仅地点模式）→ 固定 HTTPS Overpass 服务有限重试/备用服务 → OSM node/way 验证 → 无 shell 的 netconvert → 非 internal 可行驶 edge/junction 验证。

每个 Overpass 地址最多尝试 3 次，重试等待 2 秒、4 秒，再切换备用地址；HTTP 200 的错误 HTML 也会被判为失败，不会交给 netconvert。整个技能仍受 SkillRuntime 总超时和取消控制。

- `real_network_<年月日_时分秒_微秒>.osm.xml`
- `real_network_<年月日_时分秒_微秒>.net.xml`
- `manifest.json`：参数、bbox、节点/边/信号灯数量、SUMO/技能版本、来源、署名以及 `conversion_log`。仅在可行驶路网校验通过后标记 `validated: true`。metadata/log 两个逻辑产物都由 manifest 提供，HTTP 日志下载会提取转换日志文本。

作业输出位于 `outputs/<安全用户标识>__<归属摘要>/output_<时间后缀>/`，目录和文件时间后缀一致，使用 Asia/Shanghai。成功后移除执行占位文件，目录内只保留上述三份文件；作业执行器补充任务 ID、归属、最终状态及错误。旧 workspace 产物继续按数据库中的已保存路径读取。

提供总超时、HTTP 超时和 asyncio 取消。取消或超时会回收 netconvert 子进程；中间文件保留，不能作为成功产物使用。

OSM 数据署名：© OpenStreetMap contributors，https://www.openstreetmap.org/copyright 。公开展示衍生数据时应保留署名并遵循 ODbL。
