"""Small real SUMO files for the live browser suite. No service stubs."""
import shutil
from pathlib import Path
from test_network_edit import NetworkEditTests
from test_traffic_skills import TrafficSkillTests

async def branches(case,out):
    d=out/'inputs'
    d.mkdir(exist_ok=True)
    ed=NetworkEditTests()
    f=TrafficSkillTests()
    for test in (ed,f):
        case.addCleanup(test.doCleanups)
        await test.asyncSetUp()
    net=d/'人民路.net.xml'
    grid=d/'grid.net.xml'
    demand=d/'morning.rou.xml'
    shutil.copyfile(ed.source,net)
    shutil.copyfile(f.source,grid)
    demand.write_text('<routes>'+''.join(f'<vehicle id="car{i}" depart="{5*i}"><route edges="A0A1 A1B1 B1B2 B2C2"/></vehicle>' for i in range(12))+'</routes>')
    data={}
    def add(key,start,detail='',files=()):
        if key[:2] not in ('nq','tq'): detail+='。输出到默认目录。'
        data[key]=(start,detail,files)
    pair=[grid,demand]
    secondary=[('查一下这份人民路路网的整体概况，告诉我道路总数',[net]),('查一下这份早高峰车流的车辆总数',pair)]
    add('nq-summary','帮我查询路网整体概况','请统计附件里路网的道路数和节点数。',[net])
    add('te-scale_global','我想把车流整体按比例放大','把附件中的整份车流放大为原来的2倍',pair)
    add('ng-simplified','我想生成简化网格路网','规格3×3，路长300米，每个方向3条车道')
    add('tg-random','帮我生成随机车流','用附件路网，0至60秒随机生成8辆小汽车',[grid])
    add('tq-vehicle_total','帮我查询车流的车辆总数','统计附件中车流的所有车辆。',pair)
    add('ne-set_speed','我要修改路网中的道路限速','把附件路网中道路ID为 east 的道路限速改成30公里/小时',[net])
    for name,start,more in [
        ('search_roads','我想按路名搜索路网里的道路','查找人民路-east'),
        ('road_details','请查询路网中的道路详情和限速','查道路 ID east'),
        ('search_junctions','我想在路网中查找路口','查找路口编号 n1'),
        ('lane_details','我想查询路网中的车道详情','车道 ID 是 east_0'),
        ('connections','帮我查询路口的车道连接关系','查路口 n1 的全部连接'),
        ('compare','帮我对比两份路网的差异','以人民路.net.xml 为原版，和 grid.net.xml 对比'),
        ('validate','帮我检查路网的合法性和连通性','检查附件的整个路网'),
        ('visualize','请把路网可视化，我要看路网图','展示附件里的完整路网图')]:
        add('nq-'+name,start,more,[net,grid] if name=='compare' else [net])
    for name,start,more in [
        ('delete_edges','我要从路网中删除道路','只删除道路 ID east'),
        ('set_lane_count','我要修改路网中的车道数量','把道路 east 改为1车道'),
        ('set_permissions','我要修改车道的通行权限','禁止货车 truck 通过车道 east_0'),
        ('set_oneway','要把路网里的双向路改成单行道','在 east 和 east_reverse 这一对中只保留 east 方向'),
        ('set_connections','我想修改路网的车道连接关系','删除道路 east 的0号车道到 north 的0号车道的连接'),
        ('crop','我想按道路编号裁剪路网','只保留 east、north、west、south 这四条道路'),
        ('add_edge','我想在路网中新增道路','从路口 n0 到 n2 新建一条直线双向道路，命名为新增道路，ID 为 diagonal，每方向1车道，限速30公里/小时')]:
        add('ne-'+name,start,'针对本次所附路网，'+more,[net])
    for name,start,more in [
        ('vehicle_types','我要查询车流中的车型分布','统计全部车辆类型和数量'),
        ('time_distribution','查询车流的出发时间分布','按30秒间隔统计'),
        ('od_distribution','我要查询车流的OD分布','统计全部起终点对及出行量'),
        ('edge_usage','我要查车流经过某条道路的车辆数量','查经过道路 ID A1B1 的车辆数'),
        ('vehicle_route','查询车流中某辆车的行驶路线','车辆ID是 car0'),
        ('turn_ratio','我要查询车流的路口转向比例','查路口 A1 的 A0A1 进口各转向占比'),
        ('adjust_vehicles','我要按辆数减少车流中的车辆','从全路网车流中减少3辆小汽车'),
        ('adjust_od','我想增加指定时段某个OD对的车流量','0到60秒，从道路 A0A1 到道路 B2C2 增加3辆小汽车'),
        ('scale_local','我要按比例调整指定道路的车流','把途经道路 ID A1B1 的车流放大为原来的2倍'),
        ('redistribute_vehicle_mix','我要重新分配车流的车型比例','全路网车流调整为小汽车75%，货车25%，总量不变'),
        ('reroute','我想修改车流路线让部分车绕行','让经过道路 ID A1B1 的车辆中50%绕开这条道路')]:
        add(('tq-' if start.startswith(('查询','我要查')) else 'te-')+name,start,'使用本次附件路网和车流，'+more,pair)
    import json, subprocess, sumolib
    from helpers import ROOT
    def box(zone,x,y,w,h):
        return dict(type='Feature',properties={'zone_id':zone} if zone else {},
                    geometry=dict(type='Polygon',coordinates=[[[x,y],[w,y],[w,h],[x,h],[x,y]]]))
    polygon=d/'boundary.geojson'
    zones=d/'district.geojson'
    polygon.write_text(json.dumps(dict(type='FeatureCollection',features=[box(None,116.399,39.899,116.405,39.905)])))
    zones.write_text(json.dumps(dict(type='FeatureCollection',features=[
        box('west',116.399,39.899,116.402,39.905),box('east',116.402,39.899,116.405,39.905)])))
    points=d/'trips.csv'
    points.write_text('O_lon,O_lat,D_lon,D_lat\n116.399,39.899,116.405,39.905\n')
    add('ng-bbox','我要按经纬度边界框下载真实路网','西南角为东经116.399度、北纬39.899度，东北角东经116.405度、北纬39.905度')
    add('ng-place_area','我要按地名下载真实路网','地名是广州大学城')
    add('ng-coordinate_radius','按中心坐标和半径帮我下载真实路网','中心经度116.402、纬度39.902，半径400米')
    add('ng-polygon','我想按多边形范围下载真实路网','用附件的GeoJSON多边形范围',[polygon])
    add('ng-od_extent','我想按OD出行需求范围下载真实路网','用附件CSV里全部起终点经纬度确定范围',[points])
    add('ng-taz_extent','我想按交通分区范围下载真实路网','使用附件里全部交通分区的范围',[zones])
    add('tg-od_pair','我想按指定道路起终点生成车流',
        f'用附件路网，起点道路ID为 {f.a}，终点道路ID为 {f.b}，0至60秒生成5辆小汽车',[grid])
    for method,label,info in [('taz_od','交通分区OD矩阵','按分区文件和矩阵中01区到02区的需求生成4辆车'),
        ('turn_ratio','交叉口转向比例','按inflows.csv的入口流量和turns.csv的转向概率生成'),
        ('detector','道路检测器流量','按counts.csv的检测器观测值生成，自动生成候选路线')]:
        sources=f.params(method)['input_files']
        inputs=[grid]
        for role,file in sources.items():
            if role=='route_pool': continue
            target=d/Path(file).name
            shutil.copyfile(file,target)
            inputs.append(target)
        add('tg-'+method,'我想用'+label+'生成车流','使用本次附件，0至60秒，车型小汽车。'+info,inputs)
    real=d/'geo.net.xml'
    subprocess.run(['netconvert','--osm-files',str(ROOT/'tests/fixtures/roads.osm.xml'),'-o',str(real)],check=True)
    network=sumolib.net.readNet(str(real))
    shape=network.getEdges()[0].getShape()
    a,b=shape[0],shape[-1]
    def pt(k):
        return ','.join(str(i) for i in network.convertXY2LonLat(*(x+(y-x)*k for x,y in zip(a,b))))
    od=d/'geo.csv'
    gps=d/'gps.csv'
    od.write_text('origin_lon,origin_lat,destination_lon,destination_lat,begin,end,vehicle_count\n'+pt(.2)+','+pt(.8)+',0,60,4\n')
    gps.write_text('vehicle_id,timestamp,lon,lat\n'+''.join(f'car1,{i*5},{pt(k)}\n' for i,k in enumerate([.2,.5,.8])))
    add('tg-geo_od','我想用经纬度OD数据生成车流','基于附件路网和OD表，坐标为WGS84，0到60秒，按表中需求生成4辆小汽车',[real,od])
    add('tg-gps','我想用GPS车辆轨迹生成车流','基于附件路网和轨迹表，坐标为WGS84，timestamp是仿真秒，小汽车，仿真时段0至60秒',[real,gps])
    assert len(data)==44
    return data,secondary
