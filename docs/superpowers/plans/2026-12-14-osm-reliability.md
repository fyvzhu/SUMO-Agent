# OSM reliability, unrestricted extents and terminal notifications

Authorized by the user's latest implementation request. Preserve current work;
do not commit or push. Reuse the existing diagnosis, MySQL and six-mode runners.

- [x] Capture the failing responses and compare fyvzhu/sumo_agent at ca9b482.
- [x] Add failing regressions for city extents, HTML errors, alternate download
  paths, bounded/fair retries, failure stages, notifications and Loguru context.
- [x] Remove application area/radius caps, keeping coordinate validity checks.
- [x] Fix download failover using live evidence, preserve XML security, record
  stage and accurate data source, and expose useful concise terminal messages.
- [x] Configure Loguru for application and standard-library/framework logs, with
  request/job context and no model credentials or request bodies in routine logs.
- [x] Simplify submission wording, notify terminal results in chat without
  duplicates across polling/reload, and show only successful resources at right.
- [x] Run existing isolated MySQL suite and frontend regressions/build; submit
  all six real input modes through Vite/backend/model/MySQL to actual SUMO.
- [x] Record observed network causes, exact successful/failed coverage and limits.

Initial evidence: primary Overpass POST timed out at 15 s; both kumi.systems and
the reference's private.coffee returned HTTP 200 XHTML, with an explicit runtime
error opening /opt/osm/db//osm3s_osm_base Unix_Socket::7. Same small bbox succeeded
using the standard OSM map API (200 application/xml, 1,035,502 bytes). Windows
reload subprocess probe and fixture netconvert succeeded. These are recorded in
tests/osm_diagnosis_20261214_before.json. Do not report the source outage as SUMO
validation failure or solve it by allowing DTD parsing.

Completed: 176/176 tests passed, zero skipped, isolated MySQL; frontend 5/5 plus
send regression/build passed. Seven real jobs (grid plus all six real input modes)
succeeded through Vite, actual model, backend, MySQL and SUMO; artifacts downloaded
successfully. Real Edge verified success/failure notifications, no duplicates after
poll/reload and no sidebar job records. Full Beijing extent resolved and reached
confirmation in real dialogue; whole-city data download was not submitted/tested.
Detailed record: tests/COMPLETION_OSM_RELIABILITY_2026-12-14.txt.
