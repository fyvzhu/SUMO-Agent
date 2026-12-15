"""Shared directory guidance and confirmation for file-producing flows."""
from pathlib import Path

OUTPUT_GUIDANCE = (
    r'如需指定输出目录，可在提供参数时一并说明，例如“输出目录为 D:\SUMO输出”；'
    '未指定时，系统将按默认规则自动创建目录。'
)
OUTPUT_CHANGE_GUIDANCE = r'如需更改输出目录，请直接回复“输出目录为 D:\SUMO输出”。'
CONFIRMATION_GUIDANCE = '回复“确认”后提交任务；回复“取消”将取消当前任务。'


def add_output_guidance(task, messages):
    """Explain the optional directory once per task, including interrupted starts."""
    if task.slots.get('_output_guidance_shown'):
        return
    message = next((message for message in messages if message.text), None)
    if message is not None:
        message.text += '\n' + OUTPUT_GUIDANCE
        task.slots['_output_guidance_shown'] = True


def output_summary(slots, session_id):
    """Show the actual directory and how to change it before confirmation."""
    if slots.get('output_dir'):
        slots['output_dir'] = str(Path(slots['output_dir']).expanduser().resolve())
        directory = slots['output_dir']
    else:
        directory = f'自动创建 outputs/用户标识/{session_id}/output_时间后缀/'
    return '\n'.join(('输出目录：' + directory, OUTPUT_CHANGE_GUIDANCE, CONFIRMATION_GUIDANCE))


def output_directory_error(task, error):
    """Keep the parameters and require a fresh user confirmation after failure."""
    task.slots.pop('user_confirmation', None)
    task.confirmed_fingerprint = None
    task.action_request_id = None
    return f'指定的输出目录无法使用：{error}\n{OUTPUT_CHANGE_GUIDANCE}\n更改后请核对参数并重新确认。'
