# SUMO Skill 开发说明

业务指南只描述模型可选的操作。注册、版本和执行入口由 SkillRegistry 管理。下列本机入口仅用于开发，调用者负责核实来源与输出目录。

## 维护业务指南

以[真实路网生成](real-network-generation-skill/SKILL.md)为例，边界框、地名等六种方式共享下载目标、确认流程和输出，因此放在一个 Skill 下。只有业务目标、资源权限或执行流程需要独立管理时才新增 Skill。

先在注册表和操作定义中核实能力。frontmatter 的 `name` 必须和目录及注册名一致，`description` 说明适用目标和容易混淆的场景。正文按下表组织。

| 标题 | 写作要求 |
| --- | --- |
| 本轮决策依据 | 用户希望得到什么，哪些相似请求属于其他能力。 |
| 操作选择 | 每个操作使用真实操作名和区分线索。指导类文档只描述决策。 |
| 输入与澄清 | 说明来源、必要信息、可复用条件和会改变结果的歧义。字段类型及范围由当前工具提供。 |
| 执行与结果 | 区分只读、待授权、已提交和已完成，写明能从回执得出的结论。 |
| 复核依据与纠错边界 | 列出常见误判、可核实的修正和必须由用户决定的事项。 |
| 按需资料 | 按触发条件链接本目录中的说明和示例，标明文件用途。 |

新增操作后核对 `backend/skill_runtime/operations.py` 和相应指南中的操作表。开发命令留在本页。主 Agent 只读挂载已登记的业务与指导文档，内部可视化由查询入口调用。

## 简化路网

受控入口为 `builtin:simplified-network-generation-skill`，注册表决定代码入口，frontmatter 不执行代码。

```python
await SkillRuntime(skill_root).invoke("simplified-network-generation-skill",
    {"nx": 3, "ny": 3, "road_length_m": 100, "lanes": 1}, output_dir)
```

CLI：`python backend/sumo_skills/simplified-network-generation-skill/scripts/generate.py --parameters parameters.json --output-dir outputs/example`

## 本地路网查询

从任意工作目录运行，source 与 parameters 均为 JSON 对象：

```console
python backend/sumo_skills/network-query-skill/scripts/query.py --source source.json --parameters query.json
```

source JSON：`{"net_path":"/trusted/network.net.xml","osm_path":"/trusted/source.osm.xml"}`。
查询 JSON：`{"operation":"search_roads","road_name":"中山路","limit":20,"offset":0}`。

本地 CLI 和 Agent 共用 QueryRequest、QueryParameters 与 execute_query。对比时由可信调用方在 source JSON 提供 other_path，参数使用 compare。

## Road-name research and provenance

This package is a fresh implementation. No source code was copied or vendored
from the projects below, and none is imported at runtime.

- [OSMnx settings](https://github.com/gboeing/osmnx/blob/main/osmnx/settings.py),
  reviewed through the GitHub connector: `useful_tags_way` preserves `name` by
  default, but does not list Chinese/alternate-name tags. A name lookup must retain
  explicit `name:zh`, `alt_name`, `short_name` and other useful names independently.
- [SUMO network format](https://sumo.dlr.de/docs/Networks/SUMO_Road_Networks.html):
  lane shapes and connection XML are authoritative simulation geometry; geographic
  conversion requires the original projection and network offset. The special
  `!`, `-` and `.` projection declarations are not treated as invertible metric CRS.
- Local `参考代码/kra35-prismx-agentsumo-main` (AgentSUMO, MIT),
  `agentsumo_mcp/utils/sumo_utils.py` and `customization/network_editor.py`: reviewed
  road lookup, geocoding and editor input patterns. This package keeps lookup
  separate from mutation and does not adopt silent geographic fallback behavior.
- Local `参考代码/ASTRA-SUMO-main` (MIT),
  `plugins/astra-sumo/src/astra_sumo/road_network/adapters/sumo.py`: reviewed the
  distinction between observed `origId` evidence and rule-derived edge IDs. This
  package accepts explicit metadata only, and never infers OSM lineage from an
  arbitrary edge identifier.
- Local `参考代码/SimSkill-V1-main` (Apache-2.0),
  `semantic-memory/abstract-network-generation.md` and
  `procedural-memory-for-graph-view/load-osm-network.md`: reviewed unnamed synthetic
  networks and the OSM conversion pipeline, including original-name/street-name
  preservation. No SimSkill implementation or procedural scripts were reused.

OSM names describe the linked source snapshot, not guaranteed current street signs.
The supplied OSM artifact must belong to the same server-owned generation source;
numeric `origId` metadata alone cannot authenticate an unrelated OSM file. Explicit
multi-way metadata may provide multiple names, which are retained as evidence.
Disconnected components with the same name remain separate selection groups.
Connected streets sharing a name cannot always be distinguished without local
knowledge, so callers should present resolved edge IDs/geometry before editing.

Catalog parsing is a full XML snapshot in memory. No cross-request cache is used,
so file changes cannot return an old catalog and request overlays cannot contaminate
another user's result. Geographic searching scans candidate polylines; very large
networks may benefit from a future fingerprint-keyed spatial index.
