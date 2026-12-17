---
name: simplified-network-generation-skill
description: 使用 SUMO netgenerate 生成固定双向规则网格路网并验证可执行性。
metadata:
  version: "1.0.0"
---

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
