"""Supplementary wording stress set. Same fixture IDs, values, outcomes and simulator."""

PARAPHRASES = {
    '路网生成-grid':('下载一张简化的棋盘路网','规格3×3，路口相距100米，单向一条车道'),
    '路网生成-coordinate_radius':('取一个圆形范围内的真实路网','圆心的经纬度依次为116.4005和39.9005，半径0.3公里'),
    '路网查询-search_roads':('根据道路名称查询路网','人民路-east'),
    '路网查询-summary':('看看路网整体有多少节点和道路',''),
    '路网修改-set_speed':('调整车道速度上限','让 east_0 限速10米每秒'),
    '路网修改-set_lane_count':('修改路段的车道数量','将 east 修改为1车道'),
    '可视化-network':('把整张路网画出来给我看',''),
    '车流生成-random.medium':('生成随机车流，从第0秒到第3600秒','生成中度车流'),
    '车流生成-taz_od':('根据交通小区边界和分区之间的需求矩阵生成前60秒的车流，从0秒开始',''),
    '车流生成-detector.map':('按探头编号和位置对照表，把0至60秒的检测计数转换为车流',''),
    '车流查询-vehicle_total':('查询车流总数',''),
    '车流查询-time_distribution':('每隔一刻钟统计一次计划出发的车辆数',''),
    '车流修改-adjust_vehicles.increase':('在这份车流里添车','加1辆小客车（passenger）'),
    '车流修改-adjust_od.decrease':('从指定起终点的车流里减车','0至60秒，从 x 开往 y 的乘用车少1辆'),
    '车流修改-scale_local.decrease':('只缩减某条路上的车流，允许全网总量变化','把经过 a 的车减掉一半'),
    '车流修改-reroute':('保持总数不变，让部分车辆换条路走','经过 a 的一半车辆绕行'),
}


def variants(cases):
    return {k:dict(cases[k], goal=g, detail=d) for k,(g,d) in PARAPHRASES.items()}
