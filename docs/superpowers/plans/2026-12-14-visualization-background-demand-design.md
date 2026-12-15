# Network visualization and optional backgrounds

**Goal:** Deliver interactive network/target/actual-diff views and optional projected OSM background generation; then document seven traffic-demand Skills and Flow design without implementing demand generation.

**Architecture:** One read-only network-visualization-skill returns deterministic geometry from owned network files. Editing confirmations carry version-bound preview descriptors; completed edits expose actual before/after comparison. A shared Canvas viewer supports local SUMO XY (including grids), zoom/pan/hit inspection, layers and PNG export. Optional polyconvert is integrated into real-network generation using unmodified OSM scene features and the final validated NET projection; background results are independent of successful road generation. Existing owned jobs/artifact storage serves outputs and GUI configurations. Standard SKILL.md packages, no skill.yaml.

**Constraints:** Preserve current three dialogue flows, confirmation, sessions, TTL, filenames and immutable edited sources. No tests imports in production. Do not implement seven traffic-demand Skills yet. Do not install dependencies, commit/push, or stop user servers.

- [x] Add red regression tests using existing SUMO fixtures for view geometry, highlights, actual diffs, optional backgrounds and failure isolation.
- [x] Implement visualization Skill, owned/versioned API, confirmation/history/result preview descriptors and interactive viewer including images/export.
- [x] Implement optional background OSM selection, polyconvert and actual SUMO load checks; artifact/API/UI registration, source projection and later enrichment support; simple/context GUI export.
- [x] Test native SUMO, session ownership, stale preview protection, normal/empty/failing backgrounds, compiled Vue and actual model/Vite/MySQL/Edge end to end. Final independent review and targeted fixes.
- [x] Update tutorial and evidence. Read local reference code and installed SUMO tools; propose parameter/file/Flow contracts for seven demand Skills, with boundary-only random demand.

**Review focus:** final rather than imagined diff; attribute-only changes; lane permissions/directions; stale source/parameters; arbitrary client paths; optional-background timeout/cancellation; empty feature output; coordinate frame after edits; large geometry rendering and non-geographic grids.
