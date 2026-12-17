"""Read-only early feedback, before a user confirms a demand job."""
import asyncio
from .traffic_io import table,is_xml,require,number,interval

class MissingInput(ValueError):
    def __init__(self,role,message):super().__init__(message);self.role=role

async def preflight(request,files,catalog):
    if request.method=='od_pair':
        for reference in (request.origin,*request.via_edge_ids,request.destination):
            if reference in catalog.edges:continue
            selection=catalog.search_roads(reference)
            if len(selection['edge_ids'])!=1:raise ValueError('起点、终点或途经道路未唯一定位，请提供具体方向的 Edge ID：'+reference)
    needs_geography=request.method in {'geo_od','gps'} or (request.method=='taz_od' and 'zones' in files and not is_xml(files['zones']))
    if needs_geography and request.crs=='EPSG:4326' and catalog._inverse is None:
        raise ValueError('该路网没有地理投影；真实经纬度不能直接用于未配准网格。可明确使用 local_xy 或选择真实路网。')
    def check():
        for role,path in files.items():
            if is_xml(path) or role in {'zones','route_pool'}:continue
            rows=table(path)
            fields={
                'od_data':(['origin_lon','origin_lat','destination_lon','destination_lat'] if 'origin_lon' in rows[0] else ['O_lon','O_lat','D_lon','D_lat']),
                'od_matrix':['origin_zone','destination_zone','vehicle_count'],
                'inflows':['source_edge'],'turns':['from_edge','to_edge','probability'],
                'gps':['vehicle_id','timestamp','lon','lat'],'detectors':['detector_id','lane_id','pos_m']}
            if role=='counts':
                if request.engine=='dfrouter':required=['Detector','Time','qPKW','qLKW','vPKW','vLKW']
                elif 'detector_id' in rows[0]:
                    if 'detectors' not in files:raise MissingInput('detectors','按 detector_id 计数还需要上传检测器位置映射文件')
                    required=['detector_id','count']
                else:required=['edge_id','count']
            else:required=fields.get(role,[])
            for row in rows:
                require(row,required)
                if 'begin' in row or 'end' in row:interval(row,request)
                if 'count' in row:number(row['count'],'计数',integer=True)
    await asyncio.to_thread(check)
