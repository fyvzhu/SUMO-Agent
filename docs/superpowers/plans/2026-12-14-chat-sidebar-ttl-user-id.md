# Chat sidebar, user identity and session TTL implementation plan

> Execute inline with superpowers:executing-plans, with an independent final review.

**Goal:** Implement left sessions / center chat / right resources, persistent session deletion, user_id API naming, compact icon-only user messages, and prove interruption/resumption and E_Agent's 60-minute sliding idle timeout.

**Architecture:** Keep the existing Vue components and MySQL dialogue JSON. Canonical HTTP identity is user_id; accept sender_id as a compatibility alias while preserving stored ownership hashes and physical database columns. Remove activity updates from session selection. Expired message sessions close, clear working context and create a new session, whose ID is returned to the browser. Session deletion removes owned dialogue state only, preserving generated files and job records.

**References:** Local chatgpt-web-main sidebar List.vue and chat store deleteHistory; E_Agent-master dialogue_engine._prepare_session, task processor and state. Reuse behavior without adding Naive UI or copying entire components.

**Tech stack:** Vue 3/Vite, FastAPI/Pydantic, existing MySQL JSON storage, Loguru, native SUMO and Playwright/Edge for integration verification.

**Rulings:** Keep physical sender_id storage and legacy request aliases to avoid destructive identity migration; public user_id is canonical. Delete conversation state/history, retain generated files and jobs. Preserve original strict >3600-second idle semantics. Add response session_id to synchronize TTL rollover. Review found upload intake crossing the threshold and sends during pending deletion; both were reproduced with failing regression tests and fixed before final verification.

**Constraints:** No Turn labels or textual user '你' in chat; use frontend_materials/用户.png. Only left panel creates sessions; no duplicate chat-header button. Smaller text and vertical padding. Backend retains turn IDs/history and contextual logs. Production never imports tests. Do not commit, push, or stop user services.

**Review focus:** deleted or foreign session IDs; deleting the final/active/nonactive session; late responses during switches; explicit-session requests bypassing TTL; replay and uploaded files at expiry; 3600-second boundary and persisted context reactivation.

- [x] Add failing tests for persistent delete, user_id/legacy identity, explicit-session TTL boundaries and uploads; reuse native operation fixtures for at least three distinct suspension/resumption chains.
- [x] Implement state deletion/expiry, service/API delete, canonical user_id contracts, effective response session IDs, turn/expiry logs. Preserve old storage.
- [x] Implement left sessions with delete confirmation, empty-state handling and races; remove header new-chat button and turn labels, use user image, compact three-column styles.
- [x] Adapt existing frontend tests and live harness; test real Vue/API/MySQL/SUMO, three real-model suspension/resumption scenarios, TTL with controlled timestamps, and real Edge layout/deletion.
- [x] Run isolated full suite, frontend regression and production build; inspect browser; update tutorial and completion evidence.

**Validation:** Inject time in tests rather than wait 60 minutes. Verify expired tasks/focus/paused stack are cleared but historical turns and files survive. Explicit session history/list reads must not renew TTL. Automatic resumption restores state and asks for missing parameters or renewed confirmation; never silently authorizes generation/edit writes.
