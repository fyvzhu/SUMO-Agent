"""Inputs from the previous live Guangzhou University Town run only."""
from pathlib import Path

async def branches(case,out):
    base=out.parent
    net=base/'gen/ng-place_area-full.net.xml'
    data={}
    data['tg-random']=('帮我在广州大学城路网上生成随机车流','路网见附件，仿真0至3600秒，随机生成约600辆小汽车，输出到默认目录。',[net])
    for op,request,detail in [
        ('set_speed','我要修改路网中某一段的限速','道路 ID 1322773462#0 的限速改为30公里/小时'),
        ('set_permissions','我想修改车道的通行权限','只禁止货车 truck 使用车道 1322773462#0_0，旁边车道 1322773462#0_1 必须保持不变'),
        ('set_lane_count','我要修改路段的车道数','将道路 ID 1322773462#0 从两车道改成一车道'),
        ('delete_edges','我要从路网删除指定路段','只删除道路 ID 1330333100#1，保留反向路段'),
        ('set_oneway','我要把双向路改成单行道','道路 ID 1330333100#1 和 -1330333100#1 只保留 1330333100#1 方向'),
        ('set_connections','我要修改路网的车道连接关系','只删除从 1322773462#0 的0号车道到 1322773462#1 的0号车道的连接'),
        ('crop','我要按道路编号裁剪路网','只保留以下六段道路：1330333100#0、1330333100#1、1330333100#2、-1330333100#0、-1330333100#1、-1330333100#2'),
        ('add_edge','我想在路网新增一条道路','从路口 1332071858 到路口 2245967715 新增一条单向直线道路，ID 为 campus_shortcut，名称为校园测试路，1条车道，限速30公里/小时')]:
        data['ne-'+op]=(request,'用附件广州大学城路网，'+detail+'。输出到默认目录。',[net])
    routes=base/'campSeed/tg-random-full.rou.xml'
    pair=[net,routes]
    changed=base/'campEdit/ne-delete_edges-full.net.xml'
    for op,request,detail in [
        ('summary','我想查路网整体概况','统计附件路网的道路总数和路口数'),
        ('search_roads','我想按路名搜索道路','在附件中查找大学城中大东二路，列出所有匹配的道路编号'),
        ('road_details','我要查询路段的详细信息','在附件路网中查道路 ID 1322773462#0 的限速和车道数量'),
        ('search_junctions','我想查询路口信息','查附件路网中路口 ID 12684994583 的信息'),
        ('lane_details','我想查车道详情','附件中车道 ID 1322773462#0_0 的限速和长度是多少？'),
        ('connections','我要查询路口的车道连接关系','请查附件路网中路口 ID 12684994583 的所有连接'),
        ('compare','我想比较两个版本的路网','请比较附件中原版 ng-place_area-full.net.xml 和修改后的 ne-delete_edges-full.net.xml，道路数量变化了多少？删掉了哪个道路 ID？'),
        ('validate','我要检查路网合法性','检查附件里的整份路网，告诉我校验结论和风险'),
        ('visualize','我想可视化查看路网图','展示附件中广州大学城完整路网图')]:
        data['nq-'+op]=(request,detail,[net,changed] if op=='compare' else [net])
    for op,request,detail in [
        ('vehicle_total','我想查车流的车辆总数','统计全部车辆'),
        ('vehicle_types','我想查询车流中的车型分布','统计各车型数量和占比'),
        ('time_distribution','我想查询车流出发时间分布','按每600秒一个区间，统计各区间发车数量'),
        ('od_distribution','我想查询车流OD分布','按起终点道路统计出行量，告诉我最常见的几组OD'),
        ('edge_usage','我要查通过指定道路的车辆数量','有多少车经过道路 ID 1459193570#5？'),
        ('vehicle_route','我想查询单辆车的行驶路线','请列出车辆 ID traffic_298 经过的道路编号'),
        ('turn_ratio','我要查询车流中某个路口的转向比例','查路口 ID 13382625195，进口道路 ID 1459193570#5 各个转向的数量和占比')]:
        data['tq-'+op]=(request,'使用本次上传的广州大学城路网和车流，'+detail,pair)
    for op,request,detail in [
        ('adjust_vehicles','我想按数量减少车流中的车辆','从全部车流中减少20辆小汽车'),
        ('adjust_od','我要增加特定OD对在指定时段的车流量','在仿真0到3600秒，从道路 1381978080#0 到道路 1395657834#2 增加5辆小汽车'),
        ('scale_global','我要把整个车流按比例缩放','把全部车流放大为原来的2倍'),
        ('scale_local','我要调整指定道路的局部车流比例','将经过道路 ID 1459193570#5 的车流放大到原来的2倍，其他车辆不变'),
        ('redistribute_vehicle_mix','我想调整车流中的车型比例','车辆总量保持不变，车型调整为小汽车80%、货车20%'),
        ('reroute','我要修改车流路线，让部分车辆绕行','让原本途经道路 ID 1459193570#5 的车辆中50%绕开该路段')]:
        data['te-'+op]=(request,'使用本次上传的广州大学城路网和车流，'+detail+'。输出到默认目录。',pair)
    secondary=[('查询附件中广州大学城路网的整体概况，告诉我道路总数',[net]),
               ('查询附件中广州大学城车流的车辆总数',pair)]
    return data,secondary
