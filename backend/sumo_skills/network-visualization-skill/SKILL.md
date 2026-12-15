---
name: network-visualization-skill
description: 只读展示 SUMO 路网、精确道路及车道目标、路口、连接和实际版本差异；不执行修改、不替用户确认。
metadata:
  version: "1.0.0"
---

# 路网可视化

支持 network、edges、junctions、connections、edit_target、diff。输入来自已解析的真实 ID；不能重新按名称猜测目标。默认使用 SUMO 本地 XY，适用于真实路网和规则网格。expected_source_sha256 绑定确认时的源版本。diff 比较实际文件，并保留删除道路几何。

HTTP 调用仅接受资源 ID；源路径由服务端核验归属后提供。返回结构化几何供网页缩放、点击、图层和 PNG 导出共用。
