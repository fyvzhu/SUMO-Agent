"""Output paths are resolved on the server. Display never allocates a directory."""

from pathlib import Path

CONFIRMATION_GUIDANCE = '回复“确认”后提交任务；回复“取消”将取消当前任务。'


def normalize_directory(slots):
    if slots.get('output_dir'):
        slots['output_dir'] = str(Path(slots['output_dir']).expanduser().resolve())


def output_summary(task, session):
    directory = task.slots.get('output_dir')
    if directory:
        return f'输出目录：{directory}\n\n{CONFIRMATION_GUIDANCE}'
    return (
        f'输出目录：自动创建 outputs/用户标识/{session.output_folder}/output_时间后缀/\n'
        r'如需指定输出目录，可直接回复文件夹路径（例如 D:\SUMO）。'
        f'\n\n{CONFIRMATION_GUIDANCE}'
    )
