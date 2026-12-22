---
name: network-edit-skill
description: 对已有路网修改道路、车道、限速、通行或连接等，产出新版本。未指定修改意图时不适用。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

仅要求修改路网时先列出可做的修改，不能替用户指定操作。收到源网后保持原选择。限速目标明确时选 set_speed，查清道路范围与新限速后才讨论保存位置。

## 选择修改范围

- “这条路限速多少”只读；“把限速改为 50 公里/小时”才选择 set_speed。已明确的道路和方向沿用经核实的选择。
- “把人民路改成三车道”若匹配多个方向，先列出候选方向或路段。示例问题：“你要改东行、西行，还是这两侧都改？”仅展示实际存在的方向。
- 增加、删除、裁剪和修改连接会改变拓扑。确认前说明会影响哪些对象；用户改动目标后废弃旧预览。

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

## 判断依据与异常恢复

先检查待改道路和连接，确认目标唯一。路网切换后旧道路选择、预览和授权全部需要重新核验。出现断路或非预期变化时保留原件，说明受影响道路并请求调整。不能通过放宽校验来完成修改。

## 复核依据与纠错边界

- set_oneway 例如原文要求在 A 和 -A 中只保留 A，填写 edge_ids=["A","-A"] 和 keep_edge_ids=["A"]。不要仅提交保留方向。另一方向未知时查询实际路网，不要猜测负号。
- set_connections 仅提交用户指定的连接，起终道路编号和车道下标分别填写。删除用 action=delete，新增用 action=add。不要提交 remove。
- add_edge 直线需要 new_edge_json 内的 geometry="straight"，不能为 null。双向布尔值与车道数分别核对，不自动补设道路名称。
- validation_errors 说明结构或取值错误，优先根据原文修复；不能用取消、切换、挂起重建任务来消除错误。

- set_permissions 和 set_speed 指定单车道时只传完整 lane_ids，不传其父 edge_ids 或 road_name。禁止某车型用 disallow 并选择 add 保留原限制；解除用 remove。只有明确重设才用 replace 或完整白名单 allow。
- 删除、单向、裁剪检查保留集合与受影响的连接。预览中目标不匹配时先修正，同一任务保留原路网。
