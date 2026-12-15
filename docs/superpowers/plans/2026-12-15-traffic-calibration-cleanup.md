# Traffic calibration and SUMO cleanup implementation plan

**Goal:** Implement the user's four approved changes: measured random-demand levels, real-network-only backgrounds, remove unused inherited code/test artifacts, and remove old-client compatibility while preserving current SUMO functionality.

**Spec:** User's 2026-12-15 four-point request and supplied image; subsequent instruction to continue with full regression. The user selected measured calibration, Poisson arrivals, bounded feedback, truthful metrics and version-bound caching. No additional approval gate or commits are required for implementation.

**Architecture:** Keep the existing dialogue/Flow/Skill/Worker boundaries. Add one native SUMO load-measurement module; random level requests resolve to measured rates while explicit counts/rates retain their meaning. Canonical user_id replaces old names throughout the actual contract and storage; one-time migration is separate from production reads.

## Constraints and rulings

- Preserve multi-turn clarification, memory, task suspension/resumption, strict >3600s sliding idle timeout, session ownership and server-side confirmation.
- Preserve seven traffic methods, six real-area inputs, bidirectional grids with boundary extensions, eight edits, visualization and immutable output versions.
- Background runs only for real geographic road sources and their derived edits; no simplified-source background downloads or manual legacy background job API.
- No changes to credentials, no business database cleanup, no stopping existing services, no dependency installation unless missing and genuinely needed.
- Keep current regression tests; remove obsolete compatibility assertions only when their former contract is explicitly rejected by the new contract tests.
- Calibration uses a bounded adaptive demand sweep, never the final gridlocked discharge as capacity. Probe demand initially scales with entry/exit lanes only as a search seed; final rates come from measured load.
- Default probe horizon 900 simulation seconds, warm-up fraction 0.2, at most 7 sweep probes; total calibration wall-clock budget 90s. At most 3 heavy feedback adjustments; actual full requested demand horizon is measured separately, default 3600s. Resource/time limits yield truthful failure or unmet-target reports, never fake congestion.
- Congestion requires actual in-network slowing/halting, rather than insertion backlog alone. Record planned/inserted/completed/running/waiting, departure delay, time loss, speed ratio, halting, and queue length. Short requested horizons may not reach the desired load.
- Cache identity includes source NET bytes (including signal settings), class, tool version, route pool, algorithm/options; cached data validates checksum/schema and is atomically written. Per-run verification is never skipped on cache hit.
- Tests use newly allocated isolated MySQL databases and real SUMO; preserve essential fixtures and useful browser/native runners.
- Work branch: feature/traffic-calibration-cleanup; current main/origin main are 0fb640f. New code remains uncommitted until requested.

## Tasks

- [x] 1. Original isolated suite baseline: 312/312, zero skips/errors/failures.
- [x] 2. Canonical user_id implementation and isolated identity migration tests pass; no runtime identity aliases.
- [x] 3. Retired parameters/background API/session/output/name fallbacks and dead demos removed; strict three-level output and explicit Session required. Current dispatch nodes preserved.
- [x] 4. Calibration metrics/cache/reference/budget and exact published-demand tests implemented; raw counts/rates and zero samples preserved.
- [x] 5. Two full-hour native topologies attained all three measured levels; source files unchanged, cache reused, final routing semantics verified.
- [x] 6. Retained current tests/fixtures/runners; removed 39 old scripts and 602 old output files, deleting 54 directories only after emptying verified files; tests README rewritten.
- [x] 7. Documentation and durable memory updated; final 350/350 isolated MySQL/native, frontend16/16, build, eight edits, fourteen traffic paths and two visualization cases passed. Independent review findings fixed RED→GREEN.

## Review focus

1. An old sender_id request must fail; user_id persistence, replay and ownership remain correct.
2. New/switch/expired sessions cannot leak resources after old-resource fallback removal.
3. Simplified generation/edit must not download backgrounds; real road success survives background failure.
4. Cached capacity cannot survive a changed NET/class/SUMO/options, and broken cache must rebuild.
5. Entry blocking alone is not proof of in-network heavy congestion; unachieved levels and exhausted budgets remain visible.

## Progress

- Identity, resource migration and current-contract targeted checks passed. 39 obsolete test/diagnostic/generator scripts removed; current regressions and fixtures retained.
- Two full-hour native calibration cases (grid and saved real OSM) attained all three target levels. Review then identified routing-time quantization; fixed by routing before measurement and preserving exact measured vehicles for publication. No-observation, cache-schema, low-load-reference and actual Poisson budget guards added; fresh native evidence pending.
- Final full suite: tests/results/latest/backend_suite.log and mysql_suite.json, 350/350 zero failures/errors/skips. Frontend16/16 and build passed. User-approved service pause, backup and live migration completed; services restored healthy. 116 original dialogues,31 resource IDs,29 artifact byte comparisons preserved; both preview tools report zero pending changes.
- Explicit migration order: scripts/migrate_user_identity.py (trusted outputs/workspace roots), then scripts/migrate_resources.py. Both preview by default and snapshot before --apply. Resource migration 5/5 isolated checks passed.
- Main/origin main still 0fb640f; implementation branch feature/traffic-calibration-cleanup remains uncommitted. Do not submit/push new changes unless requested.
