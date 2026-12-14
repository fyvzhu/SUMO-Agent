# Road-name research and provenance

This package is a fresh implementation. No source code was copied or vendored
from the projects below, and none is imported at runtime.

- [OSMnx settings](https://github.com/gboeing/osmnx/blob/main/osmnx/settings.py),
  reviewed through the GitHub connector: `useful_tags_way` preserves `name` by
  default, but does not list Chinese/alternate-name tags. A name lookup must retain
  explicit `name:zh`, `alt_name`, `short_name` and other useful names independently.
- [SUMO network format](https://sumo.dlr.de/docs/Networks/SUMO_Road_Networks.html):
  lane shapes and connection XML are authoritative simulation geometry; geographic
  conversion requires the original projection and network offset. The special
  `!`, `-` and `.` projection declarations are not treated as invertible metric CRS.
- Local `参考代码/kra35-prismx-agentsumo-main` (AgentSUMO, MIT),
  `agentsumo_mcp/utils/sumo_utils.py` and `customization/network_editor.py`: reviewed
  road lookup, geocoding and editor input patterns. This package keeps lookup
  separate from mutation and does not adopt silent geographic fallback behavior.
- Local `参考代码/ASTRA-SUMO-main` (MIT),
  `plugins/astra-sumo/src/astra_sumo/road_network/adapters/sumo.py`: reviewed the
  distinction between observed `origId` evidence and rule-derived edge IDs. This
  package accepts explicit metadata only, and never infers OSM lineage from an
  arbitrary edge identifier.
- Local `参考代码/SimSkill-V1-main` (Apache-2.0),
  `semantic-memory/abstract-network-generation.md` and
  `procedural-memory-for-graph-view/load-osm-network.md`: reviewed unnamed synthetic
  networks and the OSM conversion pipeline, including original-name/street-name
  preservation. No SimSkill implementation or procedural scripts were reused.

OSM names describe the linked source snapshot, not guaranteed current street signs.
The supplied OSM artifact must belong to the same server-owned generation source;
numeric `origId` metadata alone cannot authenticate an unrelated OSM file. Explicit
multi-way metadata may provide multiple names, which are retained as evidence.
Disconnected components with the same name remain separate selection groups.
Connected streets sharing a name cannot always be distinguished without local
knowledge, so callers should present resolved edge IDs/geometry before editing.

Catalog parsing is a full XML snapshot in memory. No cross-request cache is used,
so file changes cannot return an old catalog and request overlays cannot contaminate
another user's result. Geographic searching scans candidate polylines; very large
networks may benefit from a future fingerprint-keyed spatial index.
