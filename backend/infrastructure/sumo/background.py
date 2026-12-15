"""Convert the road's downloaded OSM into a validated SUMO background layer."""
import asyncio
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process


def _typemap(binary,sumo_home):
    candidates=([Path(sumo_home)/'data/typemap/osmPolyconvert.typ.xml'] if sumo_home else [])
    candidates += [Path(binary).parent.parent/'data/typemap/osmPolyconvert.typ.xml',
        Path(binary).parent.parent.parent/'data/typemap/osmPolyconvert.typ.xml']
    return next((p for p in candidates if p.is_file()),None)


async def preflight(sumo_home=''):
    """Check the required local tools before conversion."""
    binary=find_binary('polyconvert',sumo_home)
    sumo=find_binary('sumo',sumo_home)
    type_file=_typemap(binary,sumo_home)
    if type_file is None:
        raise FileNotFoundError('Missing osmPolyconvert.typ.xml; check SUMO_HOME')
    checks=[asyncio.create_task(run_process([str(tool),'--version'])) for tool in (binary,sumo)]
    try:
        await asyncio.gather(*checks)
    finally:
        for check in checks:
            if not check.done():check.cancel()
        await asyncio.gather(*checks,return_exceptions=True)
    return binary,sumo,type_file


def classify_failure(exc):
    if exc.__cause__ is not None and isinstance(exc.__cause__,Exception):return classify_failure(exc.__cause__)
    if isinstance(exc,TimeoutError):return 'timeout'
    if isinstance(exc,PermissionError):return 'file_busy'
    if isinstance(exc,FileNotFoundError):return 'missing_tool_or_file'
    return 'invalid_data_or_conversion'


async def generate_background(osm_file,net_file,run,sumo_home='',timeout_seconds=120):
    """OSM → polyconvert → SUMO loading, with no network request or cache."""
    target=None
    try:
        async with asyncio.timeout(timeout_seconds):
            binary,sumo,type_file=await preflight(sumo_home)
            with tempfile.TemporaryDirectory(prefix='sumo-background-') as temporary:
                output=Path(temporary)/'scene.poly.xml'
                command=[str(binary),'--net-file',str(net_file),'--osm-files',str(osm_file),
                    '--type-file',str(type_file),'-o',str(output)]
                logger.info('正在转换真实路网背景 osm={} net={}',Path(osm_file).name,Path(net_file).name)
                log=await run_process(command)
                from .real_network import _xml_root
                root=_xml_root(output.read_bytes(),'背景')
                if root.tag!='additional':raise ValueError('polyconvert did not return an additional document')
                polygons=len(root.findall('poly'));pois=len(root.findall('poi'));count=polygons+pois
                load_log=await run_process([str(sumo),'--net-file',str(net_file),
                    '--additional-files',str(output),'--begin','0','--end','0','--no-step-log','true'])
                target=run.reserve('.poly.xml','real_network')
                ET.ElementTree(root).write(target,encoding='utf-8',xml_declaration=True)
                logger.info('真实路网背景转换成功 polygons={} pois={} output={}',polygons,pois,target)
                return target,{'status':'ready' if count else 'empty','shape_count':count,
                    'polygon_count':polygons,'poi_count':pois,'sumo_load':'pass','conversion_log':log,'load_log':load_log}
    except Exception as exc:
        if target is not None:Path(target).unlink(missing_ok=True)
        logger.opt(exception=True).warning('真实路网背景转换失败 category={} reason={}',classify_failure(exc),str(exc))
        return None,{'status':'failed','category':classify_failure(exc),
            'shape_count':0,'error_type':type(exc).__name__,'detail':str(exc)}


class LayerOutput:
    """Reserve beside a committed road; never overwrite an existing layer."""
    def __init__(self,directory,stamp):
        from backend.infrastructure.artifacts import STAMP_FORMAT
        from datetime import datetime
        datetime.strptime(stamp,STAMP_FORMAT)
        self.directory=Path(directory);self.stamp=stamp

    def reserve(self,suffix,prefix):
        path=self.directory/(prefix+'_'+self.stamp+suffix)
        with path.open('xb'):pass
        return path


async def prepare_result_background(result,runtime,output_directory=None):
    from backend.skill_runtime.models import SkillResult
    try:
        net=Path(result.artifacts['network'])
        osm=Path(result.artifacts['osm'])
        path,diagnostic=await generate_background(osm,net,
            LayerOutput(output_directory or net.parent,result.metadata['run_stamp']),
            runtime.sumo_home,timeout_seconds=runtime.background_timeout_seconds)
        diagnostic['source_scope']='downloaded_osm'
    except Exception as exc:
        logger.opt(exception=True).warning('真实路网背景准备失败 reason={}',str(exc))
        path,diagnostic=None,{'status':'failed','category':classify_failure(exc),
            'detail':str(exc),'error_type':type(exc).__name__}
    artifacts={**result.artifacts,**({'poly':path} if path else {})}
    metadata={**result.metadata,'background':diagnostic}
    if path:metadata['artifacts']={**metadata.get('artifacts',{}),'poly':path.name}
    return SkillResult(artifacts,metadata)


async def inherit_background(source_net,source_poly,target_net,target_path,sumo_home='',crop=False):
    """Translate a verified common XY frame, validate, then publish a derived layer."""
    try:
        from .real_network import _xml_root
        from .network_query import _shape
        a=_xml_root(Path(source_net).read_bytes(),'路网');b=_xml_root(Path(target_net).read_bytes(),'路网')
        nodes=lambda root:{j.get('id'):(float(j.get('x')),float(j.get('y'))) for j in root.findall('junction') if not j.get('id','').startswith(':')}
        old,new=nodes(a),nodes(b);common=old.keys()&new.keys()
        if len(common)<2:raise ValueError('无法验证背景坐标框架')
        anchor=next(iter(common));dx=new[anchor][0]-old[anchor][0];dy=new[anchor][1]-old[anchor][1]
        if any(abs(new[k][0]-old[k][0]-dx)>.05 or abs(new[k][1]-old[k][1]-dy)>.05 for k in common):
            raise ValueError('路网坐标框架无法对齐，拒绝错误背景叠加')
        root=_xml_root(Path(source_poly).read_bytes(),'背景')
        coords=list(new.values());box=[min(p[0] for p in coords),min(p[1] for p in coords),max(p[0] for p in coords),max(p[1] for p in coords)]
        for shape in list(root):
            if shape.tag=='poly':
                points=[[x+dx,y+dy] for x,y in _shape(shape.get('shape'))]
                if crop and points and (max(p[0] for p in points)<box[0] or min(p[0] for p in points)>box[2] or max(p[1] for p in points)<box[1] or min(p[1] for p in points)>box[3]):
                    root.remove(shape);continue
                shape.set('shape',' '.join(f'{x},{y}' for x,y in points))
            elif shape.tag=='poi' and shape.get('x') is not None and shape.get('y') is not None:
                shape.set('x',str(float(shape.get('x'))+dx));shape.set('y',str(float(shape.get('y'))+dy))
        count=len(root.findall('poly'))+len(root.findall('poi'))
        with tempfile.TemporaryDirectory(prefix='sumo-background-inherit-') as directory:
            temporary=Path(directory)/'background.poly.xml'
            ET.ElementTree(root).write(temporary,encoding='utf-8',xml_declaration=True)
            async with asyncio.timeout(20):
                await run_process([str(find_binary('sumo',sumo_home)),'-n',str(target_net),
                    '--additional-files',str(temporary),'--end','0','--no-step-log','true'])
            with Path(target_path).open('xb') as stream:stream.write(temporary.read_bytes())
        logger.info('Background inherited shapes={} shift={},{}',count,dx,dy)
        return Path(target_path),{'status':'inherited' if count else 'empty','shape_count':count,'sumo_load':'pass'}
    except Exception as exc:
        logger.warning('Background inheritance failed detail={}',str(exc))
        return None,{'status':'failed','shape_count':0,'reason':'修改路网已保留，但背景未能可靠对齐，请重新补充背景。'}
