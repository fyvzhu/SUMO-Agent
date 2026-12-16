"""Fetch a complete map, splitting only when the upstream map API requires it."""
import asyncio
import xml.etree.ElementTree as ET
import httpx
from backend.infrastructure.logging import logger

def split_bbox(box):
    west,south,east,north=box
    if east-west>=north-south:
        middle=(west+east)/2
        return [west,south,middle,north],[middle,south,east,north]
    middle=(south+north)/2
    return [west,south,east,middle],[west,middle,east,north]

async def download_map(client,box,request,xml_root,endpoint):
    """No partial-map success: every tile must finish before ID-based merging."""
    elements={};tiles=0;requests=asyncio.Semaphore(2);single_payload=None
    async def children(tile):
        tasks=[asyncio.create_task(fetch(child)) for child in split_bbox(tile)]
        try:await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    async def fetch(tile):
        nonlocal tiles,single_payload
        west,south,east,north=tile
        if (east-west)*(north-south)>.25:
            await children(tile)
            return
        try:
            async with requests:
                data=await request(client,'GET',endpoint,0,params={'bbox':','.join(map(str,tile))})
        except httpx.HTTPStatusError as exc:
            detail=str(exc).lower()
            if exc.response.status_code==400 and ('too many nodes' in detail or 'maximum bbox' in detail):
                if min(east-west,north-south)<1e-7:raise
                logger.info('[区域拆分] 下载区域超过上游单次容量，拆分请求 bbox={}',tile)
                await children(tile)
                return
            raise
        root=xml_root(data,'OSM')
        if root.tag!='osm' or root.find('remark') is not None:
            raise ValueError('地图服务未返回完整 OSM 数据')
        for element in root:
            if element.tag not in {'node','way','relation'}:continue
            id_=element.get('id')
            if id_ is None:raise ValueError('OSM 元素缺少 ID')
            key=(element.tag,id_);previous=elements.get(key)
            # Tiles overlap on complete ways. Keep the newest object once.
            if previous is None or int(element.get('version','0'))>int(previous.get('version','0')):
                elements[key]=element
        tiles+=1
        single_payload=data if tiles==1 else None
        logger.debug('OSM 地图分块下载成功 tiles={} bytes={} bbox={}',tiles,len(data),tile)
    await fetch(box)
    if tiles==1:return single_payload
    merged=ET.Element('osm',version='0.6',generator='SUMO Agent')
    for kind in ('node','way','relation'):
        merged.extend(element for (tag,_),element in elements.items() if tag==kind)
    return ET.tostring(merged,encoding='utf-8',xml_declaration=True)
