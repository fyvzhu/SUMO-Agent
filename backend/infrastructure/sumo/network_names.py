"""Name retention and conservative reconstruction for old unnamed imports."""
import asyncio
import hashlib
import json
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from backend.config.config import settings
from backend.infrastructure.logging import logger
from .network_query import NetworkCatalog
from .environment import find_netconvert
from .process_runner import run_process


def preserve_osm_names(path, osm_path):
    catalog = NetworkCatalog(path, osm_path)
    for edge_id, edge in catalog.edges.items():
        evidence = catalog.road_details([edge_id])['matches'][0]['name_sources']
        tags = {}
        for row in evidence:
            if row['source'] == 'osm':
                tags.setdefault(row['key'], set()).add(row['name'])
        for key, names in tags.items():
            if key == 'name':
                if not edge.get('name'):
                    edge.set('name', sorted(names)[0])
                continue
            previous = next((p for p in edge.findall('param') if p.get('key') == key),None)
            if previous is None:
                ET.SubElement(edge,'param',key=key,value=';'.join(sorted(names)))
    ET.ElementTree(catalog.root).write(path,encoding='utf-8',xml_declaration=True)


async def legacy_name_overlay(catalog, parameters, runtime):
    """Only join regenerated IDs when every endpoint and lane geometry matches.

    No numeric Edge-ID guessing and no source artifact writes. Cache evidence is
    content-addressed by NET/OSM/profile/tool version; geometry is rechecked.
    """
    if not catalog.osm_sha256 or catalog.summary()['named_edge_count']:
        return {}
    binary = find_netconvert(runtime.netconvert_binary,runtime.sumo_home)
    profile = {k:parameters.get(k) for k in ('vehicle_classes','tls_type','include_pedestrians')}
    version = await run_process([str(binary),'--version'])
    key = hashlib.sha256(json.dumps([catalog.source_sha256,catalog.osm_sha256,profile,version],sort_keys=True).encode()).hexdigest()
    cache = settings.workspace_root/'network_names'
    cache.mkdir(parents=True,exist_ok=True)
    target = cache/(key+'.net.xml')
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix='sumo-name-recovery-') as temporary:
            candidate = Path(temporary)/'named.net.xml'
            command = [str(binary),'--osm-files',str(catalog.osm_path),'--output-file',str(candidate),
                '--keep-edges.by-vclass',','.join(parameters.get('vehicle_classes') or ['passenger']),
                '--tls.default-type',parameters.get('tls_type','static'),'--no-turnarounds',
                '--output.street-names','true','--output.original-names','true']
            if parameters.get('include_pedestrians'): command.append('--sidewalks.guess')
            await run_process(command)
            preserve_osm_names(candidate,catalog.osm_path)
            # Atomic cache publication; duplicate concurrent reconstructions are equivalent.
            staging=cache/(key+'.'+hashlib.sha256(str(candidate).encode()).hexdigest()[:12]+'.tmp')
            staging.write_bytes(candidate.read_bytes())
            staging.replace(target)
    rebuilt=await asyncio.to_thread(NetworkCatalog,target,catalog.osm_path)
    def signature(edge):
        return (edge.get('from'),edge.get('to'),[(lane.get('index'),lane.get('shape'),lane.get('length'),lane.get('speed'),
            lane.get('allow'),lane.get('disallow')) for lane in edge.findall('lane')])
    overlay={}
    for edge_id,edge in catalog.edges.items():
        other=rebuilt.edges.get(edge_id)
        if other is None or signature(edge)!=signature(other): continue
        detail=rebuilt.road_details([edge_id])['matches'][0]
        if detail['name']:
            overlay[edge_id]={'name':detail['name'],'aliases':detail['aliases'],
                'provenance':{'method':'same-osm-rebuild-verified-endpoints-and-lane-geometry',
                    'source_sha256':catalog.source_sha256,'osm_sha256':catalog.osm_sha256}}
    logger.info('Legacy name recovery verified={} total={}',len(overlay),len(catalog.edges))
    return overlay
