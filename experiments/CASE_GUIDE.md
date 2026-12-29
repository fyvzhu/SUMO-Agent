# 用例编写指南

在对应实验的 cases/ 目录按场景放置 UTF-8 JSON。可在同一文件内添加多条用例，编号不能重复。VS Code 会使用 $schema 指向的本地文件补全。下面的示例可另存为 ex02_clarification/cases/example.json。

```json
{
  "$schema": "../cases.schema.json",
  "cases": [{
    "id": "E2_101",
    "name": "缺少路口间距",
    "tags": ["grid", "one_missing"],
    "input": {"text": "生成3×3简化路网，每方向2条车道，保存到默认目录。"},
    "full_input": {"text": "生成3×3简化路网，每方向2条车道，间距200米，保存到默认目录。"},
    "responses": {"on_ask": {"road_length_m": "相邻路口间距200米。"}},
    "expected": {
      "outcome": "completed",
      "validator": "grid_network",
      "parameters": {"nx": 3, "ny": 3, "lanes": 2, "road_length_m": 200},
      "required_clarifications": ["road_length_m"]
    }
  }]
}
```

- id 的首位与实验编号相同。enabled 默认开启。标签可表示业务类型、难度、需求水平等。先运行相应模块的 run --dry-run 检查。
- input 是首轮消息。files 是相对于本实验 inputs/ 的附件数组，shared/ 开头的文件取自 experiments/inputs/shared/。勿在消息中放本地密钥、绝对路径或真实个人信息。
- setup 为前置消息。full_input 是直接对照条件使用的完整输入。steps 依次指定触发事件 when、出现次数 occurrence、适用组 variants、消息 text 与可选 files。参考 E5 修改和 E7 挂起用例。
- responses.on_ask 按后台字段名提供用户回答，on_invalid 用于错误更正，on_resource 按附件角色提供消息，on_file_error 用于替换错误附件。文字和结构化证据不一致时停止并标记待复核。确认仅支持默认目录，必须和真实交互编号匹配。不得把密钥或验收答案直接拼进提示。
- expected 描述独立验收目标。查询需 answer_pattern，匹配实际执行后的公开回复。写入类填写最终文件的关键数值。required_skills 是 E3 的目标，只有 target 组可提前读取。E4 的 fault=length_unit 将工具提议的 0.18 公里故意按 0.18 米传入，检查是否校正成 180 米。故障必须真实触发。故意错误的输入保留原文。
- E6 复制现有用例并更换成对的 .net.xml、.rou.xml。换文件后移除旧 source_sha256 与 demand_sha256，加载时会根据当前输入计算。同步调整用户授权、时段、策略标识、主指标与基准。不同需求水平各用一条独立用例。同一对比内不更换车流。
- E8 只给 paraphrases 添加含义相同的提问。统计口径见实验说明。

修改公共规则后用 `python -m experiments.ex02_clarification.run --schema` 重新生成相应编辑器提示。自定义新的验收方法时，同步更新 common/schema.py 和 common/evaluation.py。
