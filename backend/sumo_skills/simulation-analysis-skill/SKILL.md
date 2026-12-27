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

核对各算法仅有一次仿真、种子为 42、时间窗一致，关注实际到达车辆数。

## 执行与结果

ATT、AWT 只统计已到达车辆。AQL 为 MyLight 采样的平均排队长度（辆/交叉口）。完成率为到达数除以仿真秒数（辆/秒）。

## 复核依据与纠错边界

completion 越大表示每秒到达越多，delta 为绝对差值（辆/秒）。att、awt、aql 越小越好。其他 delta 为相对基准变化百分数，基准为零时不可用。以 ranking 给出的主指标结论和 best_by_metric 中的各指标最优策略编号为准。主指标按未舍入值排名，允许并列，缺测不参与排名。有效策略不足两种或 multi_green 为零时不评选最优。不同到达样本可能导致行程和等待均值偏低。
有值时 speed 为仿真步平均速度，intersection_delay 为当前连续等待的逐步均值，trip_delay 为已到达车辆相对理想速度的时间损失。路网 vehicle、trip、flow 是输入定义条数，flow 不代表车辆数。green_states 与 multi_green 统计每个控制器首套方案中的不同非黄放行状态总数和拥有多个此类状态的控制器数。

## 按需资料

查看 metrics_by_seed.csv 和 metrics_summary.csv。
