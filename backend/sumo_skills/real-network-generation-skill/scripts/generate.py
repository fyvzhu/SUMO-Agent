"""终端薄封装；业务逻辑与服务端使用相同 SkillRuntime。"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT.parent))

from backend.skill_runtime.runtime import SkillRuntime  # noqa: E402


async def _main(args: argparse.Namespace) -> None:
    parameters = json.loads(args.parameters.read_text(encoding="utf-8-sig"))
    if not isinstance(parameters, dict):
        raise ValueError("参数 JSON 必须为对象")

    async def progress(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    runtime = SkillRuntime(skill_root=BACKEND_ROOT / "sumo_skills")
    result = await runtime.invoke("real-network-generation-skill", parameters, args.output_dir, progress=progress)
    print(json.dumps({"artifacts": {key: str(value) for key, value in result.artifacts.items()},
                      "metadata": result.metadata}, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser(description="从 OSM 生成 SUMO 真实路网")
    parser.add_argument("--parameters", type=Path, required=True, help="参数 JSON 文件")
    parser.add_argument("--output-dir", type=Path, required=True, help="全新或空的产物目录")
    args = parser.parse_args()
    try:
        asyncio.run(_main(args))
        return 0
    except (KeyboardInterrupt, asyncio.CancelledError):
        print(json.dumps({"error": "真实路网生成已取消"}, ensure_ascii=False), file=sys.stderr)
        return 130
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
