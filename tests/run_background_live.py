"""Small real OSM/native-SUMO smoke, isolated from application outputs and DB."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.config.config import settings
from backend.infrastructure.logging import configure_logging
from backend.infrastructure.sumo.background import prepare_result_background
from backend.skill_runtime.runtime import SkillRuntime


async def main():
    directory=ROOT/'tests/results'/('background_live_'+uuid4().hex[:10]);directory.mkdir(parents=True)
    configure_logging(log_dir=directory/'log')
    runtime=SkillRuntime(settings.skill_root,timeout_seconds=180,http_timeout_seconds=25,
        sumo_home=settings.sumo_home,netconvert_binary=settings.netconvert_binary,user_agent=settings.osm_user_agent,
        background_timeout_seconds=90)
    report={'directory':str(directory)}
    try:
        result=await runtime.invoke('real-network-generation-skill',
            {'area_mode':'bbox','bbox':[116.3896,39.8989,116.3933,39.9059]},directory/'road')
        report.update(road_validated=result.metadata['validated'],edges=result.metadata['edges'],
            background=result.metadata['background']['status'],shapes=result.metadata['background'].get('shape_count'),
            download_source=result.metadata['download_source'])
        if 'poly' in result.artifacts:
            with tempfile.TemporaryDirectory() as temporary:
                second=await prepare_result_background(result,runtime,output_directory=Path(temporary))
                report['source_scope']=second.metadata['background'].get('source_scope')
                report['same_layer']=result.artifacts['poly'].read_bytes()==second.artifacts['poly'].read_bytes()
    except Exception as exc:
        report.update(error_type=type(exc).__name__,error=str(exc))
    result_root=ROOT/'tests/results/latest';result_root.mkdir(parents=True,exist_ok=True)
    (result_root/'background_live_result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=True))


if __name__=='__main__':asyncio.run(main())
