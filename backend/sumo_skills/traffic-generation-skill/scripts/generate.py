"""Run the unified traffic Skill with trusted local parameters."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.traffic_models import TRAFFIC_SKILL


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--parameters', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    args = parser.parse_args()
    parameters = json.loads(args.parameters.read_text(encoding='utf-8-sig'))
    runtime = SkillRuntime(Path(__file__).resolve().parents[2], timeout_seconds=240)
    result = asyncio.run(runtime.invoke(TRAFFIC_SKILL, parameters, args.output_dir))
    print(json.dumps({
        'artifacts': {k: str(v) for k, v in result.artifacts.items()},
        'vehicle_count': result.metadata['vehicle_count'],
        'method': result.metadata['method'],
    }, ensure_ascii=False))


if __name__ == '__main__':
    main()
