# Staged network input and runtime independence

Approved specification: user's 2026-12-14 request and preceding agreed dialogue.
Preserve the existing uncommitted feature work and current feature branch.

- [x] Extend existing Flow/upload tests first: concise type menu, mode-only menu
  without upload, six mode-specific prompts, file buttons only at file collection,
  exact upload label, legacy history compatibility and no premature jobs.
- [x] Update YAML messages and upload branches/control gating. Retain the old
  collect_upload step as an immediate routing collect for saved tasks. Preserve
  complete-input shortcuts and server confirmation semantics.
- [x] Audit production imports/resources. Add one independent packaging regression
  that copies production files without tests/. In an isolated Python process,
  import runtime, load Flow/skills, generate a real grid, and (when an isolated
  test DB is supplied) run FastAPI lifespan/health. Reuse existing test utilities
  only from tests; never import them from production.
- [x] Reuse full dedicated-MySQL runner, frontend upload/send regressions, build,
  and real Edge/Vite/backend upload check. Update the existing real browser probe
  to verify the staged interaction rather than create another harness.
- [x] Record exact results and limits; preserve user data/config and do not commit
  or push without a new request.

Verification: dedicated MySQL suite 165/165 passed, zero skipped; frontend upload
regression 4/4, send regression and Vite build passed. Real Edge + Vite + backend
with configured model verified mode selection, bbox parameters/confirmation,
polygon upload/confirmation, cancellation and history reload, with no page errors.
The production-only package probe passed including actual SUMO generation and
FastAPI lifespan/health against the isolated test database. Evidence and exact
commands: tests/COMPLETION_2026-12-14.txt. No new public OSM download was performed
for this dialogue-only follow-up; prior download evidence remains in the 12-13
completion record. No commit or push was performed.
