# 项目开发约束

- 开始或恢复工作先读 HANDOFF.md 与 AGENT_LEARNINGS.md，以实际源码和测试证据核实状态；不得把已讨论方案当成已实现功能。
- 保留 E_Agent 的多轮澄清、会话记忆、任务挂起/恢复及6个自然月滑动空闲超时；不同 Session 的上下文、选择对象和资源必须隔离，详见 AGENT_LEARNINGS.md。
- 生产代码不得导入 tests 或依赖测试夹具。复用已有测试与正式实现，数据库测试使用隔离 MySQL，禁止清理业务库；验证命令见 HANDOFF.md。
- 全链路统一 user_id；不保留 sender_id、旧客户端/旧参数/旧目录运行时兼容。已有持久数据采用显式、可核验的一次性迁移，禁止清空业务库；详见 AGENT_LEARNINGS.md。
- 采用 SKILL.md frontmatter + scripts/references/assets 和显式 SkillRegistry；不得恢复独立 skill.yaml，不从文档动态执行任意代码；详见 AGENT_LEARNINGS.md。
- 意图规划保留“规则、Task结构、Chitchat结构”，使用受约束工具输出；现有轨道仅 task/chitchat，勿靠堆砌提示词或放松校验修补结构错误；详见 AGENT_LEARNINGS.md。
- 已提供完整参数时跳过重复收集；缺参按当前模式逐步澄清。生成/修改必须由服务端核验用户确认，不让模型代签；详见 AGENT_LEARNINGS.md。
- 上传按钮只放在具体参数/文件收集消息下，文案“上传相关文件”；界面保持左会话、中聊天、右资源，不显示 Turn、任务记录或背景处理状态；详见 AGENT_LEARNINGS.md。
- 简化路网固定双向，只收集 nx×ny、道路长度和车道数，保留边界延伸道路；界面不额外称其“开放路网”；详见 AGENT_LEARNINGS.md。
- 真实路网保留六种区域入口，不添加人为面积上限；区分范围外包矩形与精确裁剪。保留道路名称、共享校验及连通核心/连接修复；详见 AGENT_LEARNINGS.md。
- 生成路网、修改路网、生成车流均默认输出到用户/session_编号_创建时间/新时间目录，显式指定目录优先。内部 UUID 隔离。上传原件保存在工作区。禁止覆盖原件。
- 真实路网自动用同一份完整OSM依次转换NET/POLY；不保留背景缓存或第二次背景下载。任务等待本地背景转换，失败保留合格道路并明确提示；简化来源不下载背景。诊断留控制台及日志/manifest；详见 AGENT_LEARNINGS.md。
- 统一复用 Loguru 控制台＋backend/log/app.log；日志记录操作结果和真实原因，并保留关联编号、调用位置及脱敏；详见 AGENT_LEARNINGS.md。
- 正式服务复用用户终端已启动的实例；先核对进程树及带关联编号的前端请求，不重复启动正式前后端。临时测试服务使用独立端口/库/日志并在结束后回收。
- 业务选择、确认、取消及改目录均通过对话完成。产物 Flow 声明 supports_output_dir，确认时统一展示输出位置及未指定目录时的引导。文件输入支持受控路径、上传和发送。
- 安装依赖前检查本项目 .venv，缺少才安装；实际新增依赖登记 new_requirements.txt，运行依赖维护 requirements.txt；详见 AGENT_LEARNINGS.md。
- 用户要求先讨论时不提前实现；已授权范围内完成代码和相应验证，勿用“文件存在/加载通过”代替实际功能、拥堵或真实数据精度验证；详见 AGENT_LEARNINGS.md。
- 保留已有未提交改动；提交、推送、合并、清理数据或停止用户服务须有对应授权；不读取或记录凭据。Windows/编码及安全执行经验见 AGENT_LEARNINGS.md。
- 用户要求提交并推送时，一并合并并推送 main；未明确要求提交的新改动先完成实现及验证，不自动提交。

