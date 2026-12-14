"""Local read-only CLI. Source paths are supplied separately by a trusted caller."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.infrastructure.sumo.network_query import NetworkCatalog  # noqa: E402


def _object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('JSON input must be an object')
    return value


def _catalog(source: dict) -> NetworkCatalog:
    if set(source) - {'net_path', 'osm_path'} or not isinstance(source.get('net_path'), str):
        raise ValueError('Source JSON requires net_path and optionally osm_path')
    osm_path = source.get('osm_path')
    if osm_path is not None and not isinstance(osm_path, str):
        raise ValueError('osm_path must be a string or null')
    return NetworkCatalog(Path(source['net_path']), Path(osm_path) if osm_path else None)


def run(source: dict, parameters: dict) -> dict:
    catalog = _catalog(source)
    parameters = dict(parameters)
    operation = parameters.pop('operation', 'summary')
    operations = {'summary': catalog.summary, 'roads': catalog.search_roads,
                  'road_details': catalog.road_details, 'junctions': catalog.search_junctions,
                  'lanes': catalog.lane_details, 'connections': catalog.connections}
    if operation == 'compare':
        other = parameters.pop('other_source', None)
        if parameters or not isinstance(other, dict):
            raise ValueError('compare requires other_source only')
        return catalog.compare(_catalog(other))
    if operation not in operations:
        raise ValueError('Unknown query operation')
    try:
        return operations[operation](**parameters)
    except TypeError as exc:
        raise ValueError('Invalid query parameters') from exc


def main() -> int:
    parser = argparse.ArgumentParser(description='Read-only SUMO network query')
    parser.add_argument('--source', type=Path, required=True, help='Trusted local source descriptor JSON')
    parser.add_argument('--parameters', type=Path, required=True, help='Query parameters JSON')
    args = parser.parse_args()
    # On Windows the redirected console may default to a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    try:
        result = run(_object(args.source), _object(args.parameters))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (OSError, ValueError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
