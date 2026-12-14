# Network skills and uploads implementation plan

> **For agentic workers:** Execute the approved user design with test-driven-development; independent skill, upload-parser and UI tasks may run in parallel per dispatching-parallel-agents. Root owns integration and final review.

**Goal:** Extend the existing E_Agent-based application with six real-network input modes, a bidirectional grid Skill, message-local uploads, shared verification, and explicit custom outputs.

**Architecture:** Preserve the generic task/chitchat engine and one network Flow (existing ID real_network_generation for saved-state compatibility). Add network_type=real/simplified and branch through collect steps. Typed skill models and controlled registrations remain authoritative; SKILL.md frontmatter replaces skill.yaml.

**Tech Stack:** Existing FastAPI, Pydantic, SQLAlchemy/MySQL, LangChain, Vue/Vite; SUMO netconvert/netgenerate/sumo/duarouter; pyshp/pyproj for zipped Shapefiles and CRS conversion.

**Spec:** User-approved conversation dated 2026-12-13; the binding specification is summarized below.

## Global constraints
- No new commit or push requested. Work on feature/network-modes-skills-upload; keep .env intact and preserve existing user data.
- Skills use SKILL.md (name, description, metadata.version), optional scripts/references/assets. Remove independent skill.yaml; loader still checks registered identity and cannot execute arbitrary frontmatter code.
- Real menu: bbox, place_area, coordinate_radius, polygon, od_extent, taz_extent. Do not expose place_radius; accept legacy saved tasks internally.
- Grid business inputs: nx, ny (junction counts), road_length_m, lanes per direction. Always bidirectional; internal fixed defaults for speed/control, no additional collected options.
- Upload button belongs below assistant message text, never composer. Validated file IDs bind owner and current task token; upload does not authorize execution.
- GeoJSON Polygon/MultiPolygon, coordinate OD CSV, and zipped complete Shapefile are supported. Resolve geometry/OD extent into bounded WGS84 bbox, not a claim of exact clipping.
- Default output remains new per-owner timestamp run. Explicit output_dir means direct writable destination, allowing unrelated existing files without overwriting artifacts; custom manifest gets timestamp. Preserve old downloads.
- Required structure/load validation blocks invalid networks; connectivity/routeability diagnostics distinguish pass/review_required/fail. Put reports in manifests, not extra permanent default files.
- Continue explicit fingerprinted next-turn confirmation, idempotent messages/jobs, cancellation/timeout reaping and two-track strict schema.

## Interfaces
- RealNetworkParameters: retain old fields; add place_area/polygon/od_extent/taz_extent. File modes require resolved bbox; upload_id and zone_ids may carry provenance, no server filesystem paths in skill parameters.
- SimplifiedNetworkParameters: nx,ny,road_length_m,lanes; methods required_missing(), validate_complete(), summary(). Optional fields are absent until collected.
- UploadStore(root).create(sender_id,data,filename,task_id) -> safe descriptor; get(sender_id,upload_id,task_id=None,zone_ids=None) -> safe descriptor with bbox and available_modes, never path. Reject invalid geometries, CRS, ZIP traversal/bombs and ownership mismatch.
- BotMessage upload dict optional: {task_id, label, accept, area_mode}; endpoint POST /api/uploads multipart sender_id,task_id,message_id,file -> ChatResponse after binding parsed upload to existing conversation. Replay uses stable message_id.
- Jobs retain current SQL schema: execution envelope network_type/skill_name plus semantic parameters and output binding in existing JSON; no destructive schema migration. Old jobs default real.
- Frontend uploadFile(sender,taskId,messageId,file,signal) calls /api/uploads and returns ChatResponse; consume response like normal assistant turn.

## Tasks
- [x] 1. Skill loader + two typed skills: RED tests for frontmatter loading, removed yaml, six modes/grid strict contracts, actual bidirectional netgenerate, shared load/connectivity/routeability checks; implement and run focused tests. Owner skill worker.
- [x] 2. Upload parsing/store: RED tests for GeoJSON, OD CSV, zones and projected zipped Shapefile, owner/task isolation and malformed/oversized inputs; implement and run focused tests. Owner upload worker.
- [x] 3. Message upload UI: RED frontend test for message-local button, multipart call, context switch and upload errors/retry; implement response normalization/history; build. Owner UI worker.
- [x] 4. Root integration: generic network parameter/policy and flow branches; deterministic menu-number interpretation only within current collect context; upload HTTP/service with current-task binding; summaries and explicit confirmation; job skill dispatch and custom output resolver; retain old jobs/artifacts. Write and observe failing tests before each behavior.
- [x] 5. Full verification: offline suite, dedicated MySQL tests if safe configured database available, Vite frontend/backend API tests, actual grid generation and real Overpass job, six mode paths (controlled HTTP fixtures separately identified), browser upload/button checks if available. Final independent review and user handoff with exact results/limitations.

## Review focus
- Old message buttons and cross-owner files must not mutate a new/current unrelated task.
- Mode/type edits must clear conflicting inputs and revoke confirmation; malformed new input must be atomic.
- A polygon/zone boundary cannot be silently represented as precise geometry clipping.
- Custom directories cannot overwrite another run/manifest or become unreadable through the resource API.
- Grid no-OSM output must not be rejected by the real-only worker; review_required must not masquerade as all checks passed.

## Progress / rulings
- Preflight: workspace clean at bd5bf92. SUMO binaries and sumolib available; multipart installed, pyshp/pyproj initially absent. Real model/MySQL configured in existing .env (not printed).
- Ruling: keep the supplied shared workspace and create a feature branch rather than relocate the running user project; tests and local config are ignored and live environment relies on this location.
- Ruling: retain existing Flow ID and SQL tables, extend JSON execution envelope, so saved sessions and resource IDs remain compatible.
- Ruling: initial file-based polygon/TAZ extent is bounding rectangle, consistent with studied reference implementation. No map drawing or exact clipping added.
- Implemented: SKILL.md loader and two skills; upload parser, multipart/owner/task/replay binding, message-local button and real Edge upload flow; unified Flow, summaries and custom output dispatch.
- Verification: first dedicated MySQL run 145/146 passed, zero skips; only obsolete OpenAPI expected endpoint list failed and was updated. Frontend compiled+real Edge fixture/live flows passed. Initial live grid SUCCESS; initial real download CANCELED during source reload, preserved as diagnostic, final stable-source rerun required.
- Review fixes RED→GREEN: custom DB failure preserves preexisting output directory, old confirmation fingerprints regenerate summary, safe quality report projection enables diagnostics, accepted-file replacement revokes old prompt/reconfirmation.
- Ruling: private test database uses already configured local MySQL container admin, without granting extra application-account permissions or modifying business data. Application account cannot CREATE DATABASE.

- Final verification: 159/159 dedicated MySQL tests passed, zero skips, exit0. Real grid/Overpass/custom output jobs SUCCESS;12 artifact checks;4 frontend regressions, build and real Edge upload/history checks passed. Completion report: tests/COMPLETION_2026-12-13.txt.
