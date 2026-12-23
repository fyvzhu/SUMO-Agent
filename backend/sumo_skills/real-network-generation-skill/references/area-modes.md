# Real-network input modes

The application collects the following modes before calling this Skill. The
execution model always resolves them to a bounded WGS84 `[west,south,east,north]`
rectangle. Neither accepting polygon input nor a place name proves exact clipping.

| Mode | Input | Resolution |
| --- | --- | --- |
| bbox | Four finite WGS84 boundary values | Use directly after area validation |
| place_area | Detailed place/administrative name | Nominatim candidate bbox, ambiguity requires clarification; application confirms resolved bbox before execution |
| coordinate_radius | Longitude, latitude, radius in kilometres | External rectangle of requested neighbourhood |
| polygon | Uploaded Polygon/MultiPolygon GeoJSON | Validated and projected geometry extent |
| od_extent | CSV columns O_lon,O_lat,D_lon,D_lat | Validate every row, derive buffered extent; this does not generate demand |
| taz_extent | Zone GeoJSON or complete Shapefile ZIP | Bounding rectangle of all features in the file |

Only these six modes are accepted. Retired place/radius and background flag requests are rejected.

Attach files using the plus button beside the chat input, drag files into the
composer, or select an existing resource. Send them with or without text. The
server binds an opaque upload ID to the owner and task; models cannot supply
server paths or fabricate upload IDs. Inputs never authorize generation: the
confirmed summary includes parsed file name and bbox, and edits revoke approval.

GeoJSON coordinates default to WGS84 only when no CRS is declared. Explicit CRS
must parse, then coordinates are transformed with pyproj. Zone identifiers use
zone_id, taz_id, taz, zone, id or Feature.id. Shapefile ZIP includes exactly one
same-stem shp/shx/dbf/prj dataset. ZIP paths, symlinks, expansion sizes and geometry
complexity are bounded. See backend/uploads/README.md for implementation limits.

Examples: [OD](../assets/od_template.csv), [polygon](../assets/polygon_example.geojson), [TAZ](../assets/taz_example.geojson). Samples locate a small Beijing area; they are input
templates, not claims about official traffic-zone boundaries.
