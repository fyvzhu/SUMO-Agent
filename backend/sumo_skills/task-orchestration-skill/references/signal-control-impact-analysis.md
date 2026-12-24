# 对比不同信号控制策略

先选 signal-control-skill 收集比较目标。已有路网和车流时直接使用，按需补充公交站。缺少源文件且用户要求生成时，将路网、车流生成作为前置任务，分别确认并复用成功产物。不要自行编造 OD 需求。
确认实验参数后提交一次，服务端统一执行。执行、统计和解读分别参考 simulation-run-skill、simulation-analysis-skill、simulation-report-skill。后台根据核验过的指标生成一份分析，用同一份证据分别写聊天回复和分点报告。没有通过核验时保留数据报告，不补写结论。
