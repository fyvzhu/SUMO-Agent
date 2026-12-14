"""Terminal wrapper for the registered simplified network skill."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BACKEND_ROOT.parent))
from backend.skill_runtime.runtime import SkillRuntime


async def _main(args):
    parameters = json.loads(args.parameters.read_text(encoding='utf-8-sig'))
    if not isinstance(parameters, dict):
        raise ValueError('参数 JSON 必须为对象')
    async def progress(message):
        print(message, file=sys.stderr, flush=True)
    result = await SkillRuntime(BACKEND_ROOT / 'sumo_skills').invoke(
        'simplified-network-generation-skill', parameters, args.output_dir, progress=progress)
    print(json.dumps({'artifacts': {k: str(v) for k, v in result.artifacts.items()}, 'metadata': result.metadata}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description='生成 SUMO 双向网格路网')
    parser.add_argument('--parameters', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    try:
        asyncio.run(_main(parser.parse_args()))
        return 0
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except Exception as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
