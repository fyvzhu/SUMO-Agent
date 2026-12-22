"""Task-local output choice. No filesystem writes until the confirmed operation."""
import os
import re
from pathlib import Path

from backend.infrastructure.logging import logger


def normalize_directory(slots):
    if slots.get('output_dir'):
        slots['output_dir'] = str(Path(slots['output_dir']).expanduser().resolve())


def directory_choice(text, *, standalone=False):
    """Only explicit choices. Ignore incidental mentions, negations and questions."""
    text = (text or '').strip().rstrip('。！!')
    if standalone:
        match = re.fullmatch(r'(?:请|就)?(?:用|选|使用|选择|恢复|改为|采用|保存到|放在)?'
                             r'(默认|自定义)(?:输出)?(?:目录|文件夹|路径|位置)?(?:吧|即可)?', text)
    else:
        match = re.search(r'(?:^|[，,。；;\s])(?:请)?(?:输出|保存)?(?:用|选|使用|选择|采用|存到|保存到|放在|输出到)?'
                          r'(默认|自定义)(?:输出)?(?:目录|文件夹|路径|位置)(?:即可)?(?:$|[，,。；;\s])', text)
    if match:
        return 'default' if match[1] == '默认' else 'custom'


def set_mode(task, mode):
    from .confirmation import invalidate_confirmation
    invalidate_confirmation(task)
    task.slots.pop('output_dir', None)
    task.output_mode = mode
    task.status = 'active'
    logger.info('[输出选择] task={} mode={} 等待重新核验', task.task_id, mode)


def output_gap(task):
    """Derive unmet obligations without allocating or choosing a default for the user."""
    if task.output_mode == 'default' and not task.slots.get('output_dir'):
        return None
    if task.output_mode != 'custom':
        return 'output_mode', '保存位置，用户需选择默认会话目录或自定义文件夹，也可直接给出绝对路径'
    value = task.slots.get('output_dir')
    if not value:
        return 'output_dir', '自定义输出文件夹的绝对路径，可改用默认目录'
    try:
        path = Path(value)
        if path.is_absolute() and len(value) <= 2048:
            parent = next((p for p in (path, *path.parents) if p.exists()), None)
            if parent and parent.is_dir() and os.access(parent, os.W_OK):
                return None
    except (ValueError, OSError):
        pass
    return 'output_dir', '当前路径不可用，需要可写入的文件夹绝对路径或选择默认目录'
