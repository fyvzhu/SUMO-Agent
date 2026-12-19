"""Actual OSM → NET → POLY verification for user-reported places; no business DB."""
import argparse,asyncio,json,sys,time
from pathlib import Path
from datetime import datetime
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from backend.config.config import settings
from backend.infrastructure.logging import configure_logging,logger
from backend.skill_runtime.runtime import SkillRuntime

async def main():
    parser=argparse.ArgumentParser();parser.add_argument('--only',nargs='+');parser.add_argument('--resume',action='store_true');parser.add_argument('--replay',action='store_true');args=parser.parse_args()
    root=ROOT/'tests/results'/('place_live_'+datetime.now().strftime('%Y%m%d_%H%M%S'));root.mkdir(parents=True)
    configure_logging(log_dir=root/'log')
    latest=ROOT/'tests/results/latest';latest.mkdir(parents=True,exist_ok=True)
    previous=json.loads((latest/'place_repair_live.json').read_text(encoding='utf-8')) if args.resume or args.replay else {'cases':[]}
    report={'directory':str(root),'cases':[] if args.replay else list(previous['cases'])}
    runtime=SkillRuntime(settings.skill_root,timeout_seconds=900,http_timeout_seconds=45,
        sumo_home=settings.sumo_home,netconvert_binary=settings.netconvert_binary,user_agent=settings.osm_user_agent,
        background_timeout_seconds=180)
    cases=[('tiananmen','北京天安门'),('university','广州大学城'),('chancheng','佛山禅城区'),('baoan','深圳宝安区'),('tianhe','广州天河区')]
    for key,place in cases:
        if args.only and key not in args.only:continue
        started=time.monotonic();case={'place':place,'directory':str(root/key)}
        try:
            parameters={'area_mode':'place_area','location':place}
            if args.replay:
                from unittest.mock import AsyncMock,patch
                from backend.infrastructure.sumo import real_network as rn
                original=next(c for c in previous['cases'] if c['place']==place and c['status']=='passed')
                parameters={'area_mode':'bbox','bbox':original['bbox']}
                with patch.object(rn,'_download_osm',AsyncMock(return_value=(Path(original['artifacts']['osm']).read_bytes(),rn.OSM_MAP_ENDPOINT))) as download:
                    result=await runtime.invoke('real-network-generation-skill',parameters,root/key)
                download.assert_awaited_once()
                background = result.metadata['background']
                assert background['shape_count'] == original['background']['shape_count']
                assert 'cache' not in background and background['sumo_load'] == 'pass'
                case['download_evidence']=original['directory'];case['verification']='native_replay_of_downloaded_osm'
            else:
                result=await runtime.invoke('real-network-generation-skill',parameters,root/key)
                case['verification']='live_http_and_native_sumo'
            case.update(status='passed' if 'poly' in result.artifacts else 'background_missing',edges=result.metadata['edges'],
                bbox=result.metadata['bbox'],background=result.metadata.get('background'),
                artifacts={k:str(v) for k,v in result.artifacts.items()},validation=result.metadata['validation'])
        except Exception as exc:case.update(status='failed',error_type=type(exc).__name__,error=str(exc))
        case['elapsed_seconds']=round(time.monotonic()-started,2)
        report['cases']=[c for c in report['cases'] if c['place']!=place]+[case]
        (root/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        if not args.replay:
            (latest/'place_repair_live.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        logger.info('实测结果 place={} status={} seconds={}',place,case['status'],case['elapsed_seconds'])
    print('REPORT='+str(root/'result.json'),flush=True)
    expected = {place for key,place in cases if not args.only or key in args.only}
    passed = {c['place'] for c in report['cases'] if c['status']=='passed'}
    if not expected or expected - passed:
        raise SystemExit('未完成验证的地点 '+str(expected - passed))

if __name__=='__main__':asyncio.run(main())
