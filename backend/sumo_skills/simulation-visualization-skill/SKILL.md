---
name: simulation-visualization-skill
description: 用 SUMO GUI 直接仿真已有路网与车流。仅预览，不比较算法。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

用 SUMO GUI 直接仿真已有路网与车流。仅预览，不比较算法。

## 操作选择

| 操作 | 判断依据 |
| --- | --- |
| `simulate` | 用 SUMO GUI 直接仿真已有路网与车流。 |

## 输入与澄清

绑定 source_network、source_demand，有公交站时绑定 stops。询问标准模式 standard 或真实世界模式 real_world。

## 执行与结果

参数齐全后执行预览，关闭窗口结束。

## 复核依据与纠错边界

无背景图层时真实世界模式只改变显示方案。

## 按需资料

对比结果的精确回放请使用该条报告下方的 SUMO 仿真按钮。
