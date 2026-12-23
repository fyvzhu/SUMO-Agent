---
name: simulation-run-skill
description: 信号对比任务的仿真执行说明。
metadata:
  version: "1.0.0"
---

## 本轮决策依据

信号对比任务的仿真执行说明。

## 操作选择

| 操作 | 判断依据 |
| --- | --- |
| `run` | 信号对比任务的仿真执行说明。 |

## 输入与澄清

使用相同的路网、需求和时间窗，按策略和种子配对。

## 执行与结果

每次启动独立 SUMO 进程，首种子记录实际灯态。

## 复核依据与纠错边界

单次失败只重试当前运行，取消后停止后续运行。

## 按需资料

信号策略见 signal-control-skill/references/controllers.md。
