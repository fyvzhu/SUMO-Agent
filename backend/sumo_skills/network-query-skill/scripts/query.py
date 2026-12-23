"""Local read-only CLI. Source paths are supplied separately by a trusted caller."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.infrastructure.sumo.query_execution import execute_query
from backend.skill_runtime.query_models import QueryParameters, QueryRequest


def _object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('JSON input must be an object')
    return value


def run(source: dict, parameters: dict) -> dict:
    """The CLI supplies trusted file paths, never a second operation vocabulary."""
    if set(source) - {'net_path', 'osm_path', 'other_path'} or not source.get('net_path'):
        raise ValueError('Source requires net_path and optionally osm_path, other_path')
    request = QueryRequest.model_validate(parameters)
    if request.other_network_id or (request.operation == 'compare') != bool(source.get('other_path')):
        raise ValueError('Provide other_path in source only for compare')
    query = QueryParameters(**request.model_dump(), source_file=source['net_path'],
                            osm_file=source.get('osm_path'), other_file=source.get('other_path'))
    return asyncio.run(execute_query(query))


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
