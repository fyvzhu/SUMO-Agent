"""Opt-in native full-hour measured demand; never touches the application DB."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.skill_runtime.runtime import SkillRuntime


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--network', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    runtime = SkillRuntime(ROOT/'backend/sumo_skills', timeout_seconds=240,
                           traffic_cache_root=root/'cache')
    if args.network:
        source = root/'source.net.xml'
        source.write_bytes(args.network.resolve().read_bytes())
    else:
        grid = await runtime.invoke('simplified-network-generation-skill',
            {'nx':3,'ny':3,'road_length_m':100,'lanes':1}, root/'source')
        source = grid.artifacts['network']
    source_bytes = source.read_bytes()
    report = {'source_sha256':hashlib.sha256(source_bytes).hexdigest(), 'cases':[]}
    for level in ('light','medium','heavy'):
        result = await runtime.invoke('traffic-random-generation-skill',
            {'method':'random','traffic_level':level,'source_file':str(source),
             'source_sha256':report['source_sha256']}, root/level)
        data = result.metadata['validation']
        case = {k:data[k] for k in ('target_level','achieved_level','target_met','rate_vph',
                'calibration_cache','capacity_vph','load_metrics')}
        case['source_unchanged'] = source.read_bytes() == source_bytes
        report['cases'].append(case)
        (root/'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(case), flush=True)
    report['passed'] = all(c['target_met'] and c['source_unchanged'] for c in report['cases'])
    (root/'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
