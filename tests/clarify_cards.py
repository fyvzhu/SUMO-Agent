"""Second arm: one tool contract per operation, mapped to the same registered skills."""
import clarify_live as live
from clarify_live import *

CARDS=RUN/'cards'
CARDS.mkdir(exist_ok=True)
tools={}
def group(skill,field,files,descriptions):
    for desc in descriptions.splitlines():
        if not desc.strip():continue
        alias=desc.split()[0]
        mode=alias.split('.')[-1]
        if field:
            assert mode in str(REG.get(skill).parameter_model.model_fields[field].annotation)
        tools[alias]=(skill,{field:mode} if field else {},files+' '+desc[len(alias):].strip())
group(S,None,'','grid 简化网格 nx ny road_length_m lanes')
group(R,'area_mode','',"""
place_area 地名 location
coordinate_radius 中心半径 center_lon center_lat radius_km
bbox 西南东北 bbox=[西,南,东,北]
polygon 多边形 @area
od_extent OD点范围 @area
taz_extent 交通分区范围 @area""")
group(NQ,'operation','@source_file',"""
q.summary 概况
q.search_roads 按名称查找 road_name
q.road_details 道路详情 edge_ids[]
q.search_junctions 路口信息 junction_id或road_names[]
q.lane_details 车道属性 lane_ids[]
q.connections 文字连接查询 edge_ids[]
q.compare 文字对比 @other_file
q.validate 校验
q.visualize 查询可视化入口""")
group(NE,'operation','@source_file',"""
edit.set_speed 限速 lane_ids[]或edge_ids[] speed_kmh
edit.delete_edges 删除道路 edge_ids[]
edit.set_lane_count 改车道数 edge_ids[] num_lanes
edit.set_permissions 通行权限 lane_ids[]或edge_ids[] allow[]或disallow[]
edit.set_oneway 双向改单向 edge_ids[双向全部] keep_edge_ids[保留]
edit.set_connections 改连接 connections=[{from_edge,to_edge,from_lane:整数,to_lane:整数,action:add/delete}]
edit.crop 裁剪 crop_edge_ids[]或bbox[]
edit.add_edge 新增道路 new_edge={id,from_junction,to_junction,num_lanes,speed_kmh,name,geometry:straight,bidirectional:布尔}""")
group(V,'operation','@source_file',"""
draw.network 绘制路网
draw.edges 道路高亮 edge_ids[]
draw.junctions 路口高亮 junction_ids[]
draw.connections 连接图 edge_ids[]
draw.diff 差异图 @other_file""")
for method,desc in dict(random='随机 traffic_level=light/medium/heavy 或 vehicle_count 或 rate_vph',
        od_pair='道路OD origin destination 可选via_edge_ids[] 及vehicle_count或rate_vph，或仅@edge_od批量表',
        geo_od='坐标OD @od_data 可选crs',taz_od='分区 @zones @od_matrix',
        turn_ratio='转向 @inflows @turns',detector='检测器 @counts 按编号另需@detectors 可选@route_pool 可选engine=dfrouter',
        gps='GPS @gps 可选crs').items():
    group(TRAFFIC_SKILLS[method],None,'@source_file','gen.'+method+' '+desc)
group(TQ,'operation','@source_file @demand_file',"""
stat.vehicle_total 车辆总数
stat.vehicle_types 车型分布
stat.time_distribution 发车分布 interval秒
stat.od_distribution OD分布
stat.edge_usage 经过道路的车辆数 road
stat.vehicle_route 单车路线 vehicle_id
stat.turn_ratio 转向比例 junction_id approach""")
group(TE,'operation','@source_file @demand_file',"""
change.adjust_vehicles 车辆增减 direction=increase/decrease count vehicle_class
change.adjust_od 指定OD增减 direction=increase/decrease count vehicle_class origin destination begin end
change.scale_global 整体缩放 factor
change.scale_local 局部缩放改变总数 road factor
change.redistribute_vehicle_mix 车型比例 vehicle_mix=[{vehicle_class,percentage}]
change.reroute 保持总量绕行 road percentage""")
PROMPT2="""通过自然语言协助用户完成SUMO任务。仅输出JSON：{"rewrite":"简述目标","tool":"下列一个工具名或空字符串","ask":"中文追问或空字符串","params":{},"files":{}}。综合整段对话保留已知事实。意图含糊先问关键选择。逐项检查所选工具的必填项和文件，缺失时ask只询问缺项，文件询问本地路径，勿使用代号向用户提问。全部具备则ask必须为空，由服务器校验和确认，不自行执行或声称完成。用户已给的标识直接使用，存在性由程序检查，不要反复确认。
@标记文件角色，只在files中传，不含@，值仅为F加数字，不带括号文件名。source_file=路网，other_file=第二份路网，demand_file=车流。params只放下列列出的业务字段，ID字符串，数字用JSON数值，[]表示数组，车型用SUMO英文，factor为调整后倍数，percentage为0到100，时间单位秒。gen开头的工具另可选begin,end(默认0到3600)、vehicle_class、seed，坐标系crs用local_xy或EPSG:4326。不可擅自填入可选参数。未列出的参数由系统处理。
""" + '\n'.join(k+' '+v[2] for k,v in tools.items())

async def evaluate(llm,sem,k,c,v):
    dest=CARDS/f'{k}-{v}.json'
    if dest.exists():return
    async with sem:
        start=time.monotonic()
        rec=dict(key=k,v=v,model=get_llm().model_name,refs={},steps=[],tokens=0)
        history=[('system',PROMPT2)]
        try:
            for user in turns(c,v):
                msg=expose(user,rec['refs'])
                history.append(('human',msg))
                res=await llm.ainvoke(history)
                rec['tokens']+=(res.usage_metadata or {}).get('total_tokens',0)
                obj=json.loads(res.content)
                history.append(('ai',res.content))
                s,fixed,_=tools.get(obj['tool'],('',{},''))
                obj['skill']=s
                if any(t in obj['params'] and obj['params'][t]!=w for t,w in fixed.items()):
                    raise ValueError('inconsistent tool')
                obj['params'].update(fixed)
                rec['steps'].append(dict(user=msg,reply=obj))
                if not obj['ask']:break
        except Exception as e:rec['error']=type(e).__name__
        rec['elapsed']=round(time.monotonic()-start,2)
        save(dest,rec)
        print(k,v,len(rec['steps']),rec.get('error',''),flush=True)
async def run():
    llm=get_llm().bind(response_format={'type':'json_object'},max_tokens=480)
    sem=asyncio.Semaphore(10)
    jobs=[(k,c,v) for v in range(1,6) for k,c in matrix().items()]
    random.Random(1123).shuffle(jobs)
    (RUN/'cards_prompt.txt').write_text(PROMPT2,encoding='utf8')
    await asyncio.gather(*(evaluate(llm,sem,*job) for job in jobs))
if __name__=='__main__': asyncio.run(run())
