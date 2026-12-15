# GPS 车辆轨迹参数说明

GPS CSV或适配FCD XML：vehicle_id、timestamp、lon、lat。每车至少两个不同时间点。实际日期需含时区time_origin；经纬度需要投影。逐点候选与最终覆盖验证，保留首时刻为depart，不仅输出route定义。默认不补缺段，不宣称已知匹配准确率。

共同默认：begin=0、end=3600（仿真秒）、vehicle_class=passenger、seed=42。CSV使用UTF-8；数值必须有限、计数非负整数、时间位于请求时段。实际日期指定time_origin及其时区。默认crs=EPSG:4326，local_xy须明确声明。

字段全集和类型见TrafficRequest/TrafficParameters。应用会先收集方式、路网、必需参数/文件，再展示确认摘要；完整输入不重复追问。修改源版本或参数后必须重新确认。输入只在相同用户和Session复用。

本机工具约束：routeSampler需要NumPy；dfrouter Time为分钟、速度km/h；tracemapper.py是小写文件名且原生输出route定义，执行器补对应vehicle。结果未经过完整时域交通仿真，不将加载通过当成拥堵、拟合或匹配精度保证。

操作示例见项目md文档/教程.md。模板是格式样例，不是真实测量数据。
