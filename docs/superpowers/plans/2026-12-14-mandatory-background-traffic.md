# Mandatory backgrounds and seven demand Skills Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans task by task.

**Goal:** Require validated background preparation for real OSM resources and implement all seven agreed demand methods, with boundary-only Poisson light/medium/heavy defaults.

**Architecture:** Reuse durable jobs, owned/session output store, SkillRuntime, standard SKILL.md and generic dialogue Flow policies. Typed traffic requests reference immutable owned networks and input resources; only workers resolve trusted files. A traffic_generation Flow gathers mode-specific fields/files, confirms once and executes one of seven Skills. Native routing and validation publish successes; no production tests imports.

**Tech Stack:** Existing Python/FastAPI/Pydantic/MySQL/Vue and installed SUMO 1.26 tools; NumPy for SUMO routeSampler. No Git publication.

**Spec:** md文档/车流生成方案.md plus user-approved defaults in conversation: mandatory background, random boundary+Poisson, default0–3600s, seed42, degree0.2/0.8/1.5, passenger. All seven modes authorized.

## Global Constraints

- Preserve all existing uncommitted work and sessions/TTL/interrupt/resume; remain on feature/chat-sidebar-ttl-user-id.
- Mandatory background: no user switch; empty supported-feature result is valid empty POLY; tool/parse/load failure means unsuccessful task, original partial outputs remain for diagnosis.
- Complete inputs skip repeated clarification, missing inputs get precise questions, mutations require explicit confirmation.
- No fake geometry/projection, silently dropped records, arbitrary client filesystem inputs, or success inferred only from exit0.
- Uploads and resources support current owner/session; native outputs immutable and version-bound.

## Review Focus

- Background empty vs failure, cancellation, old manifests with include_background=false.
- Poisson expectation vs actual count, exact-N override, fringe reachability and permissions.
- Unit/time/CRS semantics and multiple input files with different roles.
- Version changes, resource ownership/session, duplicate requests, malformed XML/ZIP/CSV.
- Each of seven methods native tool execution and both complete and multi-turn dialogue; route definitions alone are not vehicles.

## Tasks and ledger

- [x] 1. Mandatory background regression→implementation→native verification. Files real_network.py/background.py/models.py/flow and existing tests.
- [x] 2. Traffic typed models, safe input ingestion, owned/session resource and durable jobs; failing protocol/ownership tests first.
- [x] 3. Seven standard Skill packages and shared demand/native validation, native fixtures for all methods, random exact/Poisson behavior and data error tests.
- [x] 4. Traffic Flow/policy/actions and UI input/send/download/resource handling, tests for seven complete/clarified branches and interrupt/resume/TTL.
- [x] 5. Full isolated MySQL, frontend/build, actual model/browser chain, one fresh read-only final review, fix relevant findings; tutorial and evidence.

Ruling: extend the existing durable resource records with explicit resource_type traffic rather than a second queue; list_networks must filter traffic rows. Inputs use a distinct safe registry reusing upload storage primitives, with role/session metadata and integrity checks; no arbitrary path is returned to the model.

Pre-flight: Flow→typed public model→job manager→trusted worker paths→Skill models must preserve the same request snapshot, source hash and input-role map. Existing network and traffic artifact kinds must remain distinct in listing and dispatch. Generic Job cancellation/startup recovery reused.

Checkpoint 2026-12-14: mandatory background RED→GREEN (2 tests); seven native methods RED→GREEN (3 methods with seven subcases); typed contract and input ownership tests green. Flow test had one invalid expectation: withheld optional route_pool for detector; corrected to withhold required counts. Frontend and full integration remain pending.

Ruling: installed SUMO routeSampler imports NumPy, absent in the project venv; declared numpy>=1.26,<3 in runtime requirements and installed numpy2.4.6 once. User now explicitly requires check-before-install and new_requirements.txt recording; verified and recorded, no Loguru/NumPy reinstall.

Completed: seven native methods plus DFrouter mixed-type/permission fixtures; seven complete and seven clarified real-model jobs passed with Vite/MySQL/native SUMO/Edge downloads. Three traffic-aware interruption/resume pairs and idle TTL tests passed. Final review findings fixed with RED→GREEN regressions: detector bin origin, output vehicle class, duplicate lane counts, GPS point coverage/equidistant directions, and DF native mixed permissions. Explicit JSON resource identifiers no longer depend on model recopying long UUIDs. Valid Poisson zero samples retain zero rather than forcing a vehicle and still pass native SUMO load. Final evidence: tests/COMPLETION_TRAFFIC_BACKGROUND_2026-12-14.md.

Final verification: 296/296 MySQL suite passed, zero skips; frontend15/15 and Vite build passed;14 actual model jobs and7 Edge download pages passed. Latest source has no production imports of tests; new_requirements.txt records NumPy2.4.6 and no redundant dependency installation. No Git publication.
