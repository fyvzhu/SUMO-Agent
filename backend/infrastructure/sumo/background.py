"""Automatic background preparation with an independent, bounded lifetime."""
import asyncio
import hashlib
import json
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
import httpx
from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process


def _typemap(binary,sumo_home):
    candidates=([Path(sumo_home)/'data/typemap/osmPolyconvert.typ.xml'] if sumo_home else [])
    candidates += [Path(binary).parent.parent/'data/typemap/osmPolyconvert.typ.xml',
        Path(binary).parent.parent.parent/'data/typemap/osmPolyconvert.typ.xml']
    return next((p for p in candidates if p.is_file()),None)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _cache_read(directory, key, suffix, ttl):
    if directory is None:
        return None
    path=Path(directory)/(key+suffix)
    try:
        meta=json.loads(path.with_suffix(path.suffix+'.json').read_text(encoding='utf-8'))
        if path.is_symlink() or time.time()-meta['created_at']>ttl:
            return None
        data=path.read_bytes()
        if meta['sha256']!=_digest(data):
            raise ValueError('Cache checksum mismatch')
        return data
    except FileNotFoundError:
        return None
    except (OSError,ValueError,KeyError,TypeError) as exc:
        logger.warning('Background cache rejected key={} reason={}',key,str(exc))
        return None


def _cache_write(directory,key,suffix,data):
    if directory is None:
        return
    root=Path(directory);root.mkdir(parents=True,exist_ok=True)
    target=root/(key+suffix)
    from backend.infrastructure.artifacts import atomic_replace
    for path,content in ((target,data),(target.with_suffix(target.suffix+'.json'),
            json.dumps({'created_at':time.time(),'sha256':_digest(data)}).encode())):
        temporary=None
        try:
            with tempfile.NamedTemporaryFile(dir=root,delete=False) as stream:
                temporary=Path(stream.name);stream.write(content)
            atomic_replace(temporary,path)
        finally:
            if temporary is not None:temporary.unlink(missing_ok=True)


async def preflight(sumo_home=''):
    """Fail before network traffic when a required local tool is unavailable."""
    binary=find_binary('polyconvert',sumo_home)
    sumo=find_binary('sumo',sumo_home)
    type_file=_typemap(binary,sumo_home)
    if type_file is None:
        raise FileNotFoundError('Missing osmPolyconvert.typ.xml; check SUMO_HOME')
    checks=[asyncio.create_task(run_process([str(tool),'--version'])) for tool in (binary,sumo)]
    try:
        versions=await asyncio.gather(*checks)
    finally:
        for check in checks:
            if not check.done():check.cancel()
        await asyncio.gather(*checks,return_exceptions=True)
    signature=_digest((str(binary)+str(sumo)+'\n'.join(versions)).encode()+type_file.read_bytes())
    return binary,sumo,type_file,signature


def classify_failure(exc):
    if exc.__cause__ is not None and isinstance(exc.__cause__,Exception):return classify_failure(exc.__cause__)
    if isinstance(exc,httpx.HTTPStatusError):
        code=exc.response.status_code
        return 'rate_limit' if code==429 else 'upstream' if code>=500 or code in {408,425} else 'permanent_http'
    if isinstance(exc,(TimeoutError,httpx.TimeoutException)):return 'timeout'
    if isinstance(exc,httpx.TransportError):return 'transport'
    if isinstance(exc,PermissionError):return 'file_busy'
    if isinstance(exc,FileNotFoundError):return 'missing_tool_or_file'
    return 'invalid_data_or_conversion'


async def generate_background(osm_file,net_file,run,sumo_home='',timeout_seconds=45,
                              cache_dir=None,cache_ttl_seconds=86400,attempts=2):
    started=time.monotonic()
    try:
        async with asyncio.timeout(timeout_seconds):
            binary,sumo,type_file,signature=await preflight(sumo_home)
            key=_digest(Path(osm_file).read_bytes()+b'\0'+Path(net_file).read_bytes()+signature.encode())
            logger.info('Background preflight passed net={} deadline={}s cache_key={}',Path(net_file).name,timeout_seconds,key)
            with tempfile.TemporaryDirectory(prefix='sumo-background-') as temporary:
                output=Path(temporary)/'scene.poly.xml'
                from .real_network import _xml_root
                cached=_cache_read(cache_dir,key,'.poly.xml',cache_ttl_seconds)
                if cached is not None:
                    try:
                        root=_xml_root(cached,'背景缓存')
                        if root.tag!='additional':raise ValueError('Invalid polygon root')
                    except ValueError:
                        cached=None
                log='Verified artifact cache hit' if cached is not None else ''
                if cached is not None:output.write_bytes(cached)
                else:
                    command=[str(binary),'--net-file',str(net_file),'--osm-files',str(osm_file),
                        '--type-file',str(type_file),'-o',str(output)]
                    for attempt in range(attempts):
                        try:
                            async with asyncio.timeout(max(.01,min(45,timeout_seconds-(time.monotonic()-started)))):
                                log=await run_process(command)
                            break
                        except Exception as exc:
                            category=classify_failure(exc)
                            retry=category in {'timeout','file_busy'} and attempt+1<attempts
                            logger.warning('Background conversion failed attempt={} category={} retry={} reason={}',attempt+1,category,retry,str(exc))
                            if not retry:raise
                            await asyncio.sleep(min(2**attempt,2))
                root=_xml_root(output.read_bytes(),'背景')
                if root.tag!='additional':raise ValueError('polyconvert did not return an additional document')
                polygons=len(root.findall('poly'));pois=len(root.findall('poi'));count=polygons+pois
                if not count:logger.info('Background conversion valid but contained no supported scene features')
                load_log=await run_process([str(sumo),'--net-file',str(net_file),
                    '--additional-files',str(output),'--begin','0','--end','0','--no-step-log','true'])
                # Only SUMO-validated layers enter the cache, including legitimate empty layers.
                if cached is None:
                    try:_cache_write(cache_dir,key,'.poly.xml',output.read_bytes())
                    except OSError as exc:logger.warning('Background cache write skipped reason={}',str(exc))
                target=run.reserve('.poly.xml','real_network')
                ET.ElementTree(root).write(target,encoding='utf-8',xml_declaration=True)
                logger.info('Background preparation succeeded polygons={} pois={} cache={} elapsed={:.2f}s',polygons,pois,'hit' if cached is not None else 'miss',time.monotonic()-started)
                return target,{'status':'ready' if count else 'empty','shape_count':count,'polygon_count':polygons,'poi_count':pois,
                    'sumo_load':'pass','conversion_log':log,'load_log':load_log,'cache':'hit' if cached is not None else 'miss','cache_key':key}
    except (Exception,) as exc:
        logger.opt(exception=True).warning('Background preparation failed category={} road_unaffected=True elapsed={:.2f}s reason={}',classify_failure(exc),time.monotonic()-started,str(exc))
        return None,{'status':'failed','category':classify_failure(exc),
            'shape_count':0,'error_type':type(exc).__name__,'detail':str(exc)}


class LayerOutput:
    """Reserve a layer beside an already committed road without reclaiming its manifest."""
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
    """No road deadline is consumed, and background failure never raises a road failure."""
    from backend.skill_runtime.models import SkillResult
    from .real_network import _xml_root,_download_osm,_validate_osm
    timeout=getattr(runtime,'background_timeout_seconds',120)
    cache=getattr(runtime,'background_cache_root',None)
    ttl=getattr(runtime,'background_cache_ttl_seconds',86400)
    attempts=getattr(runtime,'background_attempts',2)
    temporary=None
    try:
        net=Path(result.artifacts['network'])
        if not result.artifacts.get('osm'):
            raise FileNotFoundError('No verified OSM source is available for background preparation')
        osm=Path(result.artifacts['osm'])
        async with asyncio.timeout(timeout):
            # Tool/version checks precede source download, even on a cache miss.
            await preflight(runtime.sumo_home)
            data=osm.read_bytes();_xml_root(data,'OSM')
            source_scope='osm_map' if result.metadata.get('download_source')=='osm_map' else 'scene_query'
            # A highway query can carry incidental scene tags. Only the full map
            # endpoint is evidence of complete source coverage for reuse.
            if source_scope!='osm_map':
                box=result.metadata['bbox'];key=_digest(json.dumps({'bbox':box,'query':'scene-v1'},sort_keys=True).encode())
                data=_cache_read(cache,key,'.osm.xml',ttl)
                if data is not None:
                    try:_validate_osm(data)
                    except ValueError:data=None
                if data is None:
                    logger.info('Background source download started bbox={} independent_deadline={}s',box,timeout)
                    async with httpx.AsyncClient(timeout=getattr(runtime,'background_http_timeout_seconds',20),
                            headers={'User-Agent':runtime.user_agent},follow_redirects=False) as client:
                        data,endpoint=await _download_osm(client,box,include_background=True,attempts=attempts)
                    logger.info('Background source download succeeded bytes={} endpoint={}',len(data),endpoint)
                    try:_cache_write(cache,key,'.osm.xml',data)
                    except OSError as exc:logger.warning('Background source cache write skipped reason={}',str(exc))
                else:logger.info('Background source cache hit key={}',key)
                temporary=tempfile.TemporaryDirectory(prefix='sumo-scene-source-')
                osm=Path(temporary.name)/'scene.osm.xml';osm.write_bytes(data)
            # Enclosing deadline includes HTTP/preflight/conversion; it is independent of road time.
            path,metadata=await generate_background(osm,net,LayerOutput(output_directory or net.parent,result.metadata['run_stamp']),runtime.sumo_home,
                timeout_seconds=timeout,cache_dir=cache,cache_ttl_seconds=ttl,attempts=attempts)
            metadata.update(source_scope=source_scope,source_osm_sha256=_digest(data))
    except Exception as exc:
        logger.opt(exception=True).warning('Background preparation failed category={} road_unaffected=True reason={}',classify_failure(exc),str(exc))
        path,metadata=None,{'status':'failed','category':classify_failure(exc),'detail':str(exc),'error_type':type(exc).__name__}
    finally:
        if temporary is not None:temporary.cleanup()
    artifacts={**result.artifacts,**({'poly':path} if path else {})}
    metadata={**result.metadata,'background':metadata}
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
