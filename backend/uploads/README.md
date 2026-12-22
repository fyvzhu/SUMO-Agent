# Network input uploads

`UploadStore(root).create(user_id, data, filename, task_id)` validates bytes and
stores an immutable original with canonical JSON metadata. `get(user_id,
upload_id, task_id=None, *, session_id=None)` returns a safe descriptor with
the full file extent. Pass the persistent task identity when
creating and reading task-bound uploads. No descriptor contains a storage path.

Supported inputs:

- UTF-8 GeoJSON Polygon, MultiPolygon, Feature and FeatureCollection. Undeclared
  CRS means WGS84. An explicit named CRS uses pyproj; an explicit unknown/null
  CRS is rejected. Rings must be closed, nondegenerate and free of intersections.
- UTF-8 OD CSV, optionally with a BOM. Required headers are `O_lon`, `O_lat`,
  `D_lon`, `D_lat`, matched without case or surrounding whitespace. Every row
  must be complete, with finite WGS84 longitude/latitude. Additional complete
  columns are allowed. The extent receives a 100-metre buffer on each side.
- One zipped Shapefile dataset containing matching `.shp`, `.shx`, `.dbf` and
  `.prj` components. Only polygon types are accepted. Projection comes from the
  `.prj`; nothing is extracted onto the filesystem. DBF text uses pyshp's UTF-8
  default. Encrypted, duplicate, unsafe or special ZIP entries are rejected.

Zone IDs come from case-insensitive `zone_id`, `taz_id`, `taz`, `zone`, `id`
properties, then a GeoJSON Feature's `id`. String and integer IDs are accepted.
Zone IDs are read-only metadata. All features contribute to the combined
bounding rectangle, including those with repeated or missing IDs.

Every resulting extent must pass the application's shared WGS84 bbox validator,
without an application area cap. Extents are rectangles; these parsers
do not perform exact geometry clipping or merge geometry topologically. Polygon
boundaries that touch, overlapping MultiPolygon parts, and exceptionally complex
geometry are conservatively rejected. Across separate Features, overlaps are
allowed. Shapefile ring orientation is not used to infer zoning.

Limits: 10 MiB uploaded bytes, 50 MiB ZIP uncompressed bytes, 32 ZIP entries,
10,000 polygon features, 100,000 geometry coordinates, 50,000 OD records, and
500,000 geometry segment comparisons. Excess complexity is rejected before
publication. Storage uses a SHA-256 owner directory and UUID upload directory;
filenames are display labels only. Originals and metadata are flushed before
atomic publication, and original SHA-256 integrity is checked on reads.

## File evidence and execution

The current message owns the temporary analysis cache. A repeated path read
within that message must match the initial SHA-256. CSV headers are mapped
before validation. Both the browser and local paths use the same registration
service. A read-only inspection does not register or bind the file.

For traffic inputs, `input_path` returns the original bytes for download.
`execution_path` verifies the original and, when applicable, the hash of
`mapped.csv` before returning the worker input. The confirmed summary shows
column renames. All downstream domain checks still run on the actual input.
