"""Stable user-facing failure stages, independent of raw debugging details."""


class NetworkStageError(RuntimeError):
    def __init__(self, stage, detail):
        self.stage = stage
        super().__init__(f'[{stage}] {detail}')


def failure_message(error, stage=None):
    text = str(error or '')
    if stage=='background' or '[background]' in text:
        return '环境背景生成或加载失败，路网任务尚未完成。详细原因已记录在后端日志中。'
    if stage == 'download' or '[download]' in text or '下载 OSM 失败' in text:
        return '道路数据下载失败，下载服务暂未返回有效数据。请稍后回复“请重试”，我会按原参数重新下载。'
    if stage == 'conversion' or '[conversion]' in text:
        return '道路数据已下载，但路网转换失败，未加入仿真资源。'
    if stage == 'validation' or '[validation]' in text:
        return '路网未通过必要校验，未加入仿真资源。'
    if '总时限' in text or 'timeout' in text.lower():
        return '路网生成超时，任务未完成。可调整执行时间后重试。'
    if 'interrupted' in text.lower() or 'Application stopped' in text:
        return '服务重启中断了路网生成，任务未完成，请重新提交。'
    return '路网生成失败，未加入仿真资源。详细原因已记录在后端日志中。'
