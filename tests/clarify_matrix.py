from clarify_cases import *

def matrix():
    a,b,via,to,i,j=load(RUN/'fixture.json')
    cases={}
    net={'source_file':'街区.net.xml'}
    pair={'source_file':'双路.net.xml','demand_file':'早高峰.rou.xml'}
    diff=dict(net,other_file='网格.net.xml')
    def add(group,skill,key,text,detail='',files=None,**params):
        if skill in (NQ,NE,V,TE,TQ):
            params.setdefault('operation',key.split('.')[0])
            if files is None:
                files=pair if skill in (TE,TQ) else net
        if skill==R: params['area_mode']=key
        cases[group+'-'+key]=dict(skill=skill,goal=text,detail=detail,files=files or {},params=params)
    add('路网生成',S,'grid','生成一个网格简化路网','横纵路口各3个，间距100米，每方向1车道',nx=3,ny=3,road_length_m=100,lanes=1)
    add('路网生成',R,'place_area','按地名下载真实路网','地名是 Controlled offline district',location='Controlled offline district')
    add('路网生成',R,'coordinate_radius','按中心点和半径下载真实路网','经度116.4005，纬度39.9005，半径300米',center_lon=116.4005,center_lat=39.9005,radius_km=.3)
    add('路网生成',R,'bbox','用边界框下载真实路网','西南角116.399,39.899，东北角116.402,39.902',bbox=[116.399,39.899,116.402,39.902])
    for k,t,f in [('polygon','多边形边界','边界.geojson'),('od_extent','OD 点的范围','范围.csv'),('taz_extent','全部交通分区范围','边界.geojson')]:
        add('路网生成',R,k,'按'+t+'文件下载真实路网',files={'area':f})
    def nq(key,q,**args):add('路网查询',NQ,key,q,**args)
    nq('summary','查看路网概况')
    nq('search_roads','按道路名称查找匹配道路',detail='名称是人民路-east',road_name='人民路-east')
    nq('road_details','查询道路详情',detail='道路 ID 是 east',edge_ids=['east'])
    nq('search_junctions','查路口信息',detail='路口编号 n1',junction_id='n1')
    nq('lane_details','查车道属性',detail='车道编号 east_0',lane_ids=['east_0'])
    nq('connections','查询道路连接关系，给文字',detail='道路编号 east',edge_ids=['east'])
    nq('compare','文字比较两份路网差异',files=diff)
    nq('validate','校验路网可用性')
    nq('visualize','通过路网查询返回可视化入口，暂不绘图')
    def ne(key,q,d,**args):add('路网修改',NE,key,q,d,**args)
    ne('set_speed','改车道限速','east_0 车道改到36公里每小时',lane_ids=['east_0'],speed_kmh=36)
    ne('delete_edges','删除道路','要删的 Edge ID 是 east',edge_ids=['east'])
    ne('set_lane_count','调整道路车道数','east 改成1车道',edge_ids=['east'],num_lanes=1)
    ne('set_permissions','修改车道通行权限','车道 east_0 只允许公交车和自行车',lane_ids=['east_0'],allow=['bus','bicycle'])
    ne('set_oneway','双向路改为单向','道路 east 和 east_reverse 中保留 east',edge_ids=['east','east_reverse'],keep_edge_ids=['east'])
    ne('set_connections','删除车道连接',f'删除道路 east 第{i}号车道到道路 {to} 第{j}号车道的连接',connections=[dict(from_edge='east',from_lane=i,to_edge=to,to_lane=j,action='delete')])
    ne('crop','按道路清单裁剪路网','只保留 east、east_reverse、north、north_reverse',crop_edge_ids=['east','east_reverse','north','north_reverse'])
    ne('add_edge','新增一条道路','从 n0 到 n2，ID new_road，名称新增大道，双向直线，每方向1车道，限速30公里每小时',new_edge=dict(id='new_road',from_junction='n0',to_junction='n2',num_lanes=1,speed_kmh=30,name='新增大道',geometry='straight',bidirectional=True))
    for k,q,p in [('network','画完整路网底图',{}),('edges','画图高亮道路 east',dict(edge_ids=['east'])),('junctions','画图高亮路口 n1',dict(junction_ids=['n1'])),('connections','绘制道路 east 的连接图',dict(edge_ids=['east'])),('diff','绘制两个版本的路网差异对比图',{})]:
        add('可视化',V,k,q,files=diff if k=='diff' else net,**p)
    def tg(key,q,d='',network='网格.net.xml',files=None,end=60,**args):
        add('车流生成',TRAFFIC_SKILL,key,q+'，仿真时段0到%d秒'%end,d,dict(source_file=network,**(files or {})),method=key.split('.')[0],begin=0,end=end,**args)
    for level,label in zip(['light','medium','heavy'],['轻','中','重']):
        tg('random.'+level,'生成随机车流',label+'度',traffic_level=level,end=3600)
    tg('random.count','生成随机车流','期望8辆',vehicle_count=8)
    tg('random.rate','生成随机车流','每小时480辆',rate_vph=480)
    tg('od_pair.number','按单组道路起终点新建车流',f'从 {a} 到 {b} 共5辆',origin=a,destination=b,vehicle_count=5)
    tg('od_pair.rate','按单组道路起终点新建车流',f'从 {a} 经 {via} 到 {b} 每小时300辆',origin=a,destination=b,via_edge_ids=[via],rate_vph=300)
    tg('od_pair.csv','根据多组 Edge ID 起终点CSV生成车流',files=dict(edge_od='edge_od.csv'),end=180)
    tg('geo_od','根据坐标OD表生成车流，坐标系用 local_xy',files=dict(od_data='geo.csv'),crs='local_xy')
    tg('taz_od','按交通分区文件和OD矩阵生成车流',files=dict(zones='zones.taz.xml',od_matrix='od.csv'))
    tg('turn_ratio','按交叉口转向比例和入口流量生成车流',files=dict(inflows='inflows.csv',turns='turns.csv'))
    tg('detector.edge','用道路检测器计数自动推算车流，按道路统计',files=dict(counts='counts.csv'))
    tg('detector.pool','用道路检测器计数和提供的候选路线池生成车流',files=dict(counts='counts.csv',route_pool='pool.rou.xml'))
    tg('detector.map','用检测器编号计数和映射文件生成车流',files=dict(counts='计数.csv',detectors='位置.csv'))
    tg('detector.dfrouter','用 dfrouter 分钟测量和检测器映射生成车流',network='走廊.net.xml',files=dict(counts='测量.csv',detectors='定位.csv'),engine='dfrouter')
    tg('gps','根据GPS轨迹生成车流，采用 local_xy 坐标',files=dict(gps='gps.csv'),crs='local_xy')
    def tq(k,q,d='',**args):add('车流查询',TQ,k,q,d,**args)
    tq('vehicle_total','查车流车辆总数')
    tq('vehicle_types','查车流里的车型分布')
    tq('time_distribution','查询每15分钟的发车数量分布',interval=900)
    tq('od_distribution','统计车流起终点组合分布')
    tq('edge_usage','查询经过特定道路的计划车辆数','道路 ID 是 a',road='a')
    tq('vehicle_route','查某辆车的完整规划路线','车辆编号是 v1',vehicle_id='v1')
    tq('turn_ratio','查车流里的路口转向比例','路口编号为1，进口道路 x',junction_id='1',approach='x')
    def te(k,q,d,**args):add('车流修改',TE,k,q,d,**args)
    for sign,word in [('increase','增加'),('decrease','减少')]:
        te('adjust_vehicles.'+sign,'在已有车流中'+word+'车辆','1辆乘用车',direction=sign,count=1,vehicle_class='passenger')
        te('adjust_od.'+sign,'在已有车流中'+word+'指定OD的车辆','从 x 到 y，0到60秒内1辆乘用车',direction=sign,count=1,vehicle_class='passenger',origin='x',destination='y',begin=0,end=60)
        te('scale_global.'+sign,'整体缩放已有车流',word+'50%',factor=1.5 if sign=='increase' else .5)
        te('scale_local.'+sign,'局部缩放已有车流，改变车辆总数','经过道路 a 的车辆'+word+'50%',road='a',factor=1.5 if sign=='increase' else .5)
    te('redistribute_vehicle_mix','重新分配已有车流的车型比例','乘用车与公交车各占50%',vehicle_mix=[dict(vehicle_class=c,percentage=50) for c in ('passenger','bus')])
    te('reroute','修改已有车流让部分车绕行','经过道路 a 的车辆绕行50%，总数保持不变',road='a',percentage=50)
    return cases
