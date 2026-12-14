---
name: network-edit-skill
description: 根据明确的道路、车道和路口 ID 修改路网，输出新版本并执行 SUMO 校验；源路网保持不变。
metadata:
  version: "1.0.0"
---

## 工作流程

查询所属路网 → 精确定位道路 → 收集操作参数 → 展示范围和变更摘要 → 用户确认 → 生成新版本 → 修复与校验 → 发布资源。

中文名是道路属性，不是 Edge ID。调用共享 NetworkCatalog 查找名称及 OSM 别名。模糊名称、同名道路分组以及地理解析失败必须澄清，禁止扩大范围。

## 操作

支持 set_speed、delete_edges、set_lane_count、set_permissions、set_oneway、set_connections、crop、add_edge。
参数由 backend.skill_runtime.edit_models.EditParameters 校验。通过注册的 builtin:network-edit-skill 调用。
源文件由服务器根据用户和资源 ID 解析，source_sha256 绑定用户确认的版本。原文件不得覆盖。
新增道路需要真实路口 ID、名称、车道数、限速和明确几何（或用户同意直线连接），不能猜测道路端点。
裁剪 bbox 是路网本地 XY 坐标；不是经纬度。保留道路 ID 集合可作为另一种裁剪形式。

## 输出与校验

输出新的 edited_network_时间后缀.net.xml 和 manifest.json，记录源摘要、精确编辑和前后差异。
复用共享连接修复和 SUMO 校验，编辑后不会额外提取最大子网而静默删除未确认道路。
任何失败或源版本变化都不发布新资源。详细日志留在终端及后台记录。
