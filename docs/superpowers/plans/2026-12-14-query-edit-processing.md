# Network query, edit and conditioning implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Independent core modules are delegated under dispatching-parallel-agents; root owns integration and verification.

**Goal:** Deliver two usable SUMO Skills, Chinese road-name lookup, eight versioned edit operations, backend conditioning, unobtrusive frontend results and a Chinese tutorial.

**Architecture:** Existing task/chitchat routing and YAML collect/action flows remain. Query is a read-only Skill returning structured data without a job/output directory; editing is a confirmed durable Job bound to an owned source network and source hash. Both reuse a shared catalog and validation. Generation preserves names and conditions unpublished networks, recording original backups and all processing evidence privately.

**Tech Stack:** Python/FastAPI/Pydantic/LangChain/MySQL, installed SUMO netconvert/sumo/duarouter, Vue/Vite, Loguru, standard-library unittest.

**Spec:** User's latest four requirements and the preceding accepted eight-operation/query/name design in this conversation.

## Global constraints

- No standalone skill.yaml. Each package uses SKILL.md frontmatter, scripts and references.
- Production must never import tests or require that directory to deploy.
- Keep task/chitchat only, explicit server-side edit confirmation, source ownership and replay semantics.
- Query cannot modify network files, edit cannot overwrite its source; no guessed Edge IDs or guessed geographic matches.
- Preserve existing uncommitted work and feature branch; no commit/push/install without necessity/authorization.
- Hide front-end “待检查” and technical processing diagnostics. Success copy is exactly “路网已生成，已通过必要校验，可在右侧“仿真资源栏”中查看和下载。”
- Backend must still execute validation, component extraction/connection repair where applicable and preserve detailed logs/manifests/backups.
- No area cap, no disabling XML guards or source checks, no global connection inference to invent real roads.
- Tutorial path: md文档/教程.md. User request explicitly authorizes this local Markdown deliverable.

## Review focus

- Same Chinese name for unrelated roads, fuzzy matches and location lookup failure cannot broaden an edit.
- Source version changes after preview must invalidate confirmation and fail stale queued edits.
- Lane-count/connection edits must preserve unrelated connectivity and signal identities; one-way must use confirmed actual directions.
- Conditioning cannot silently invent physical roads; discarded components and source backups remain auditable.
- Old unnamed outputs, grids without geographic projection, off-target changes and repeated messages need explicit regression coverage.

## Tasks and ownership

- [x] Catalog/name/query core (query_catalog): NetworkCatalog in infrastructure/sumo/network_query.py; Chinese/alias/provenance/exact/fuzzy/group/spatial query, lane/junction/connections/compare; query package; focused TDD.
- [x] Edit executor (edit_runtime): edit_models.py and network_edit.py; set_speed, delete_edges, set_lane_count, set_permissions, set_oneway, set_connections, crop, add_edge; real SUMO tests, immutable sources, versioned artifacts; edit package.
- [x] Conditioning (network_conditioning): network_processing.py; deterministic largest permitted component, explicit/source-bound connection repair, native revalidation and persisted originals/history; focused TDD.
- [x] Root: query model + registered read-only execution; register edit model/executor; source-bound submit_edit and worker input resolution; source/provenance/name retention during generation.
- [x] Root: network_query/network_edit YAML flows, concise per-flow instructions and slots, staged target/parameter collection, exact server confirmation and focused-object integration.
- [x] Root: remove UI quality badges/text, exact success notification, retain backend validation diagnostics; update existing frontend regressions first.
- [x] Root: reuse full isolated MySQL runner, add integration/API/version/ownership tests and no-tests packaged deployment checks; real model/Vite/API/Skill/SUMO query/edit tests for all operations with controlled fixtures, separate actual OSM download/name check.
- [x] Root: tutorial with practical copyable generation/query/eight-edit/confirmation/file-output examples; reference ledger and exact verification evidence.
- [x] Final fresh review, fix material findings, final checks and completion report.

## Interfaces

Catalog: NetworkCatalog(path,osm_path=None), .root/.edges/.nodes/.lanes; summary, search_roads, road_details, search_junctions, lane_details, connections, compare. Search returns all edge_ids plus paginated matches/groups/exact/ambiguous.

Edit: EditParameters(source_file,source_sha256,operation,edge_ids,lane_ids,speed_kmh,num_lanes,allow,disallow,keep_edge_ids,connections,bbox,crop_edge_ids,new_edge,...); async edit_network(parameters,output_dir,runtime,version,progress=None,manifest_name='manifest.json',allow_existing_output=False)->SkillResult. Local XY crop is explicit; WGS84 selectors are converted by the root-owned action/catalog layer.

Conditioning: async condition_network(path,vehicle_classes,sumo_home='',netconvert_binary='netconvert',backup_root=None,progress=None,connection_patch=None)->dict. Trusted unpublished candidate, atomic replacement after required gates, content-addressed original backup and processing records.

## Execution ledger

- Initial read: existing runtime has two output-only registered Skills; generation omits --output.street-names; editor/query flows are absent. Existing Job/ResourceAccess provides owner-checked paths, manifests and replay support to reuse.
- Research: OSMnx keeps original osmid and selected tags rather than deriving names from technical IDs; retain name:zh/alt_name explicitly. Eclipse SUMO preserves names via output.street-names. AgentSUMO location fallback returning unfiltered roads must not be copied.
- Ruling: do not copy ASTRA wholesale or introduce OSMnx runtime dependency; implement focused catalog/patch contracts on existing installed libraries.

- Final verification: 234 dedicated-MySQL tests passed without skips; frontend 5/5 and production build passed; actual model/Vite/API/MySQL/SUMO edit integration 8/8; live OSM names and unchanged legacy-source recovery verified.
