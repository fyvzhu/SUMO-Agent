---
name: real-network-generation-skill
description: 按真实地理区域下载或生成新的 SUMO 路网，支持边界框、地名、中心坐标与半径、多边形、OD 需求和交通分区六种范围。仅说下载真实路网时也应先读本指南。取回已有文件、查询属性及规则网格除外。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

为新地理区域下载路网。取回已有文件、查询路网或根据 OD 生成车流由其他入口处理。六种方式都下载 WGS84 外包矩形。

## 操作选择

| 操作 | 判断依据 |
| --- | --- |
| `bbox` | 边界框 bbox，按西、南、东、北提交四个经纬度值。 |
| `place_area` | 按地名范围生成。保留完整 location 和行政区限定词，由地名服务解析。 |
| `coordinate_radius` | 中心坐标＋半径。经度 center_lon、纬度 center_lat 和正数 radius_km。 |
| `polygon` | 多边形范围。Polygon 或 MultiPolygon 边界文件。 |
| `od_extent` | OD 需求范围。用 CSV 全部起终点经纬度确定范围并加缓冲。 |
| `taz_extent` | 交通分区范围。GeoJSON 或完整 Shapefile ZIP 内全部分区的联合范围。 |

## 输入与澄清

只说下载真实路网时列出六种方式并说明外包矩形限制。已给完整地名直接核验，不再询问方式。地名加距离需明确圆心。GeoJSON 可能是普通边界或分区，先检查文件和目标。

## 执行与结果

确认前说明实际矩形范围，圆形和多边形均不精确裁剪。区分道路校验、背景转换与空图层，背景失败时说明保留了哪些成果。

## 复核依据与纠错边界

半径米数除以 1000 并保留符号。零和负值只补半径，保留中心点。分区编号不能代替经纬度。替换文件后保留已选方式，重算范围并重新确认。

## 按需资料

检查坐标系、列名或分区结构时读[区域格式](references/area-modes.md)。需要样例时按用途选[边界](assets/polygon_example.geojson)、[分区](assets/taz_example.geojson)或[出行](assets/od_template.csv)。解释发布物时读[运行结果](references/runtime.md)。
