# Sessions, task resumption and compact UI

Goal: deliver persistent user-owned selectable sessions with independent working context, session output directories, automatic paused-flow resumption, default grid boundary roads, compact readable chat and full regression evidence.

Architecture: keep the existing MySQL dialogue JSON record and Session objects; add a per-session running-context snapshot and explicit session_id to HTTP/messages. Switching snapshots/restores only that session under the existing owner lock. Old records and old output paths stay readable. Resources/jobs store session_id in existing parameter JSON; no destructive table migration.

Tasks:
- [x] Session context snapshot/restore, create/list/history APIs, replay isolation and uploads.
- [x] Bind generation/edit jobs and new default paths to user/session/output_stamp; filter resources, enforce owned sessions, preserve legacy/custom directories.
- [x] Generic executor automatically restores the paused task and emits the existing resumed acknowledgement; domain policies renew write confirmation.
- [x] Tighten registered operation choices and collect missing nested edit fields with resumable drafts; detailed stage/session logs.
- [x] Add grid.attach-length using the requested road length; keep user copy and inputs unchanged.
- [x] Add a right-side sessions list/create/switch UI; reduce header, user row and body font/spacing while enlarging message viewport.
- [x] Reuse existing test harness for all query/edit operations, full/missing arguments, session ownership/races, pause/resume, real model/Vite/MySQL/SUMO and frontend verification.
- [x] Update tutorial and write a factual verification report. Production cannot import tests; do not commit or push.

Validation: isolated MySQL suite, native SUMO, compiled Vue tests, production build and real-model frontend-proxy dialogue checks; separate controlled OSM inputs from external download availability. Do not stop user-owned services.
