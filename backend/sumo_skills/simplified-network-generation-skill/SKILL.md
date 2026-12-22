---
name: simplified-network-generation-skill
description: 生成新的双向规则网格路网，适用于简化路网、网格规格和路口间距需求。无需已有文件，排除真实区域下载。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

选择 simplified 后直接核验已知网格参数。尺寸与长度等数值不能当作菜单序号，完整后再核实保存位置。

## 选择与澄清

规则网格不需要地区、坐标或已有文件。用 simplified 建立任务，区分网格路口数和生成后包含边界节点的实际统计。
- “3×4，间距 0.3 公里”保留两轴顺序，换算为 300 米。此时可问：“每个方向需要几条车道？”
- “双向合计三车道”无法平均分配，应说明当前模型要求每方向相同，询问每方向数目。
- 规格、长度、车道数及保存方式都明确时，直接核验并申请确认。

## 参数与调用

受控入口为 `builtin:simplified-network-generation-skill`，注册表决定代码入口，frontmatter 不执行代码。
参数模型为 `SimplifiedNetworkParameters`。仅收集 `nx`、`ny`（每轴路口数量）、`road_length_m`（相邻路口距离，米）、`lanes`（每方向车道数）。
草稿允许 null；执行前四项必须完整。数量和车道数必须是 JSON 整数，拒绝布尔值和数值文本；nx/ny 为 2–100，乘积不超过 2500；车道数为 1–10；距离大于 0、不超过 10000 m；单轴范围不超过 100 km。
固定双向、两轴距离相同、速度 13.89 m/s、priority 路口控制，不额外收集速度或控制参数。

```python
await SkillRuntime(skill_root).invoke("simplified-network-generation-skill",
    {"nx": 3, "ny": 3, "road_length_m": 100, "lanes": 1}, output_dir)
```

CLI：`python backend/sumo_skills/simplified-network-generation-skill/scripts/generate.py --parameters parameters.json --output-dir outputs/example`

## 输出与验证

默认输出为 `manifest.json` 和 `simplified_network_<Asia/Shanghai时间戳>.net.xml`。不下载或伪造 OSM。
显式自定义目录可保留无关文件，但必须使用唯一 `manifest_<时间戳>.json`，任何已有产物不得覆盖。
运行 netgenerate 后，执行结构/车道权限检查、实际 SUMO 加载、各交通类别的连通性诊断和固定随机种子 42、最多 24 条 OD 的严格 duarouter 路径探测。探测不修复路径、不忽略错误。
结构、车型权限或加载失败阻止发布。局部通行限制记为 `advisory`。路网分离或路径探测不完整等产生 `review_required`。`pass` 仅表示这些有限检查通过，不代表现实道路或交通行为保真。
manifest 保留命令、实际工具日志和完整验证报告；默认目录不保留额外验证临时文件。
生成与验证使用现有 Windows 隐藏窗口进程执行器；取消/超时回收子进程。
共享连接修复/验证通过 `network_processing.condition_network(extract_core=False)` 执行。规则网格不会因诊断结果额外删除道路；前端不显示“待检查”徽标，后台保留真实检查报告。

## 判断依据与异常恢复

先从原文和有效任务状态核对两轴路口数、间距及每方向车道数。参数与目录齐全且核验通过后申请确认，负数或非整数数量只澄清问题项。缺少地理投影的网格无法直接承载经纬度轨迹。生成后核对双向、边界延伸道路及实际通行校验。

## 复核依据与纠错边界

- 按有向 Edge 数汇报道路。规则网格内部路口为 nx × ny，边界延伸节点单列。道路对数和双向的有向边总数分开，不将边界节点误算作路口。
- 用户一次给足规格、间距、车道数时，直接核验已知项及输出偏好。纠正单项时保留其他参数。
