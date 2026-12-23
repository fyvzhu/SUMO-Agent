---
name: simulation-analysis-skill
description: 信号对比任务的指标口径。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

信号对比任务的指标口径。

## 操作选择

| 操作 | 判断依据 |
| --- | --- |
| `metrics` | 信号对比任务的指标口径。 |

## 输入与澄清

逐种子核对计划、进入、到达及未完成车辆。

## 执行与结果

ATT、AWT 只统计已到达车辆。AQL 为受控进口车道每秒停车数均值。完成率以计划车辆为分母。

## 复核依据与纠错边界

完成率使用百分点变化，其他基准为零时相对变化不可用。

## 按需资料

查看 metrics_by_seed.csv 和 metrics_summary.csv。
