"""Shared CLI plumbing; seven independent packages select their registered entry."""
import argparse,asyncio,json
from pathlib import Path
from .runtime import SkillRuntime

def main(skill):
    parser=argparse.ArgumentParser();parser.add_argument('--parameters',required=True);parser.add_argument('--output-dir',required=True)
    args=parser.parse_args();parameters=json.loads(Path(args.parameters).read_text(encoding='utf-8-sig'))
    runtime=SkillRuntime(Path(__file__).resolve().parents[1]/'sumo_skills',timeout_seconds=240)
    result=asyncio.run(runtime.invoke(skill,parameters,Path(args.output_dir)))
    print(json.dumps({'artifacts':{k:str(v) for k,v in result.artifacts.items()},'vehicle_count':result.metadata['vehicle_count']},ensure_ascii=False))
