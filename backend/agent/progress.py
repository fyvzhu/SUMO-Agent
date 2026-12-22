"""A public record of verified operations. No tool arguments, model deltas or paths."""
from dataclasses import dataclass
from time import monotonic
from typing import Literal

from backend.skill_runtime.operation_labels import AREA_LABELS, METHOD_LABELS


_SKILLS = {
    'real-network-generation-skill': '真实路网生成',
    'simplified-network-generation-skill': '简化路网生成',
    'network-edit-skill': '路网修改',
    'network-query-skill': '路网查询',
    'network-visualization-skill': '路网可视化',
    'traffic-generation-skill': '车流生成',
    'traffic-edit-skill': '车流修改',
    'traffic-query-skill': '车流查询',
    'file-analysis-skill': '文件分析',
    'task-orchestration-skill': '任务编排',
}
_ACTIONS = {
    'write_todos': '更新计划', 'select_task': '选择任务', 'choose_option': '核对选项',
    'update_task': '记录参数', 'validate_task': '核验任务条件', 'list_files': '查看会话附件',
    'list_resources': '查找会话资源', 'inspect_file': '检查文件结构', 'inspect': '核实资源信息',
    'bind_resource': '核对文件用途并绑定', 'set_output': '记录输出位置',
    'request_confirmation': '准备执行确认', 'submit_task': '提交作业', 'run_query': '查询资源',
    'suspend_task': '挂起任务', 'resume_task': '恢复任务', 'cancel_task': '取消任务',
    'cancel_job': '请求取消作业',
}
_NEEDS = {
    'area_mode': '范围方式', 'method': '车流生成方式', 'output_mode': '输出方式',
    'output_dir': '输出目录', 'location': '具体地名', 'bbox': '区域边界',
    'network_id': '源路网', 'demand_id': '源车流', 'upload_id': '区域文件',
    'nx': '横向路口数', 'ny': '纵向路口数', 'lanes': '车道数', 'road_length_m': '路口间距',
}


@dataclass(frozen=True)
class Activity:
    title: str
    status: Literal['active', 'done', 'attention', 'failed']
    detail: str = ''


def action_title(call):
    if call['name'] == 'read_file':
        parts = str(call['args'].get('file_path', '')).split('/')
        subject = _SKILLS.get(parts[2], '') if len(parts) > 2 else ''
        return '阅读' + subject + ('指南' if parts[-1] == 'SKILL.md' else '参考资料')
    return _ACTIONS.get(call['name'], '检查工具请求')


def outcome(title, name, result, task):
    # Only select labels from trusted catalogs, even for malformed or hostile inputs.
    if name == 'cancel_job' and result.get('status') == 'unavailable':
        return Activity(title, 'attention', '未找到可取消的作业')
    if name in ('select_task', 'choose_option', 'resume_task') and task:
        mode = str(task.slots.get('area_mode') or task.slots.get('method') or '')
        label = AREA_LABELS.get(mode) or METHOD_LABELS.get(mode) or _SKILLS.get(task.skill, '')
        return Activity(title, 'done', label)
    if name in ('validate_task', 'run_query', 'bind_resource'):
        if result.get('issue') or result.get('rejected_input'):
            return Activity(title, 'attention', '输入未通过核验')
        if result.get('unbound_input'):
            return Activity(title, 'attention', '有待绑定的附件')
        if 'requirements' in result:
            req = result['requirements']
            count = len(req.get('options', []))
            keys = req.get('questions') or [req.get('slot')]
            missing = '、'.join(_NEEDS[k] for k in keys if isinstance(k, str) and k in _NEEDS) or '任务信息'
            detail = f'待明确{missing}' + (f' · {count} 项可选' if count else '')
            return Activity(title, 'attention', detail)
        if result.get('ready'):
            return Activity(title, 'done', '参数已就绪')
        if result.get('authorized'):
            return Activity(title, 'done', '已核实授权')
    return Activity(title, 'done')


class Progress:
    """Per-turn trace, published as snapshots and saved with the final message."""

    def __init__(self, notify=None):
        self.start = monotonic()
        self.notify = notify
        self.steps = []
        self.current = None

    def record(self, event):
        if not isinstance(event, Activity):
            return
        self.current = event.title if event.status == 'active' else None
        if not self.current:
            self.steps.append(dict(title=event.title, status=event.status, detail=event.detail))
        if self.notify:
            self.notify(self.snapshot())

    def snapshot(self):
        return dict(elapsed_ms=round((monotonic() - self.start) * 1000),
                    current=self.current, steps=list(self.steps))

    def finish(self):
        if self.current:
            self.record(Activity(self.current, 'failed', '未获得执行结果'))
        return self.snapshot() if self.steps else None
