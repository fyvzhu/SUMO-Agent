# Background resilience and dual logging

User-approved scope: prepare backgrounds automatically, independently of validated road publication; no background status or retry UI. Improve reliability without promising unavailable upstream data. Do not change traffic demand policy.

- [x] 1. Add failing tests for independent background failures, cache integrity, bounded retry/preflight and console/file logging.
- [x] 2. Implement background source/artifact caches, classified retries, independent budgets, supervisor and restart recovery.
- [x] 3. Add UTF-8 rotating Loguru files under backend/log, preserve contextual console output and real standard-logging caller.
- [x] 4. Remove background status/repair UI, update documentation and test all affected contracts.
- [x] 5. Run full isolated MySQL/native SUMO/frontend checks and final independent review.

Ruling: road generation downloads road data first. Background work uses its own deadline and concurrency, reuses downloaded scene features, supplements only when needed, and cannot change a successful road job to failed. Internal manifests retain truthful background diagnostics. Cached layers bind exact OSM, network, tool and typemap content; they never cross coordinate frames implicitly.

Ruling: completed road records with pending background work resume on startup; shutdown cancels only the background supervisor and leaves its pending checkpoint. Failed attempts remain inspectable in logs/manifests without creating frontend jobs.

Pre-flight: Runtime and Worker share deferred-background execution contract; public metadata must omit internal background diagnostics while artifacts remain downloadable. No new third-party dependency is required.

2026-12-15 initial full verification: 305/305 passed, zero skips (tests/background_full_suite_final.log). Live OSM/native conversion: 13 edges, 140 scene shapes, second conversion cache hit with identical layer (tests/background_live_result.json).

Final independent review: three important findings (parent/child background race, unreaped preflight sibling, interrupted final-file publication) and one coverage ruling. Each reproduced by failing tests in tests/background_review_mysql_red.log; fixed in one pass. Focused MySQL test: 11/11 passed (tests/background_review_mysql_green.log). Additional source-cache and atomic-stage regressions added. Ruling: full map data is reusable based on endpoint coverage; incidental scene tags in highway-only Overpass output do not establish completeness. No fixed 4x4 traffic calibration constants were copied and traffic generation code remains unchanged in this task.

Final verification: 312/312 isolated MySQL/native tests, no skips/errors/failures (tests/background_complete_suite.log); frontend 15/15 (tests/background_frontend_final.log); Vite production build and compileall passed. Real-model/Vite/MySQL/Edge visualization run passed both simplified and real cases, with zero browser errors (tests/visualization_live_result.json, tests/background_browser_final.log). Browser tests now await a background artifact independently of road SUCCESS before asserting its viewer control. New dependencies installed: none (existing Loguru 0.8.0 reused). No commit or push performed for this task.
