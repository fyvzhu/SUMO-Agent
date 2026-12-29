# 报告结构

chat 和 summary 各为一个要点对象。两者的 facts 都选 best.主指标（如 best.att），无法排名时改用 no_rank。chat 合计约一百五十字，导读侧重决策依据，两者独立撰写。
其他字段为要点对象数组，每组一般两项。comparison 选主指标变化或对比，无法排名时用 no_rank。tradeoffs 解释等待、排队与通行效率之间的关系。efficiency 解释并行耗时，服务端用时选 best.seconds、与其他策略的差值或 wait。limitations 说明实验的局限。recommendation 在可选时引用 pick 键，再写具体复核办法。无需逐条复述图表。
