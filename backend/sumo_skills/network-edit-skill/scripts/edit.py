"""Trusted local CLI; public web callers must use owner-bound application flows."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from backend.config.config import settings
from backend.skill_runtime.runtime import SkillRuntime

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--parameters', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    runtime = SkillRuntime(settings.skill_root, sumo_home=settings.sumo_home)
    result = await runtime.invoke('network-edit-skill', json.loads(Path(args.parameters).read_text(encoding='utf-8')), Path(args.output))
    print(json.dumps(result.metadata, ensure_ascii=False))

if __name__ == '__main__':
    asyncio.run(main())
