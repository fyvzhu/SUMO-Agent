"""CLI for trusted local callers; the web API resolves owned resources instead."""
import argparse,asyncio,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
from backend.skill_runtime.runtime import SkillRuntime

async def main():
    parser=argparse.ArgumentParser();parser.add_argument('parameters',type=Path)
    args=parser.parse_args()
    result=await SkillRuntime(Path(__file__).resolve().parents[2]).invoke('network-visualization-skill',json.loads(args.parameters.read_text(encoding='utf-8')))
    print(json.dumps(result.metadata['result'],ensure_ascii=False))

if __name__=='__main__':asyncio.run(main())
