"""Contextual console and rotating UTF-8 file logs for application and ASGI."""
import inspect
import logging
import os
import re
import sys
import traceback
from pathlib import Path

from loguru import logger


def redact(text: str) -> str:
    text = re.sub(r'(?i)(bearer\s+)[^\s,;]+', r'\1[redacted]', str(text))
    text = re.sub(r"""(?ix)(["']?(?:api[_-]?key|password|authorization|access_token|token|secret|cookie)["']?\s*[=:]\s*)
        (?:"[^"]*"|'[^']*'|[^\s,;&]+)""", r'\1[redacted]', text)
    text = re.sub(r'(://)[^/\s:@]+:[^/\s@]+@', r'\1[redacted]@', text)
    text = re.sub(r'(?i)(https?://[^\s?]+)\?[^\s]+', r'\1?[redacted]', text)
    return re.sub(r'(?i)input_value=.*?(?=, input_type=|$)', 'input_value=[redacted]', text)


def _prepare(record):
    # Patch once before either sink. Keep the stack separate from the human summary.
    extra = record['extra']
    message = redact(record['message'])
    exception = record['exception']
    extra['stack'] = ''
    if exception:
        extra['stack'] = '\n' + redact(''.join(traceback.format_exception(*exception))).rstrip()
        record['exception'] = None
    record['message'] = message
    short = message.strip().splitlines()[0] if message.strip() else ''
    if exception and not extra.get('reason_in_message'):
        reason = redact(str(exception.value)).strip()
        if reason and reason not in message:
            short += '，' + reason.splitlines()[0]
    short = re.sub(r"(?i)[a-z]:[\\/][^\n<>\"']*?[\\/](?=[^\\/\s]+[.][a-z]{1,6}\b)", "…/", short)
    short = re.sub(r'\b([0-9A-Fa-f]{8})-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b', r'\1', short)
    extra['summary'] = short[:220] + ('…' if len(short) > 220 else '')
    job = str(extra.get('job_id', '-'))
    req = str(extra.get('request_id', '-'))
    if job != '-':
        extra['trace'] = ('bg=' + job[11:19]) if job.startswith('background-') else 'job=' + job[:8]
    elif req != '-':
        extra['trace'] = 'req=' + req[:8]
    else:
        extra['trace'] = '服务'
    extra['where'] = f" ({record['file'].name}:{record['line']})" if record['level'].no >= 40 else ''


class InterceptHandler(logging.Handler):
    def emit(self, record):
        # Some clients reset the HTTP logger after startup. Never forward routine URLs.
        if record.levelno < logging.WARNING and record.name.split('.')[0] in {
            'httpx', 'httpx2', 'httpcore', 'httpcore2', 'asyncio'
        }:
            return
        try:
            level = logger.level(record.levelname).name
            if record.name.startswith('langchain_openai.') and record.levelno < logging.WARNING:
                level = 'DEBUG'
        except ValueError:
            level = record.levelno
        frame, depth = inspect.currentframe(), 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, redact(record.getMessage()))


def configure_logging(level='INFO', log_dir=None, rotation='10 MB', retention='7 days', *, file_level='DEBUG'):
    # Idempotent under repeated lifespan entry and Windows development reload.
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8',errors='backslashreplace',line_buffering=True)
    logger.remove()
    logger.configure(extra={'request_id': '-', 'job_id': '-', 'session_id':'-'}, patcher=_prepare)
    directory = (Path(log_dir) if log_dir is not None else
                 Path(os.environ['LOG_DIR']) if os.environ.get('LOG_DIR') else Path(__file__).resolve().parents[1] / 'log')
    directory.mkdir(parents=True, exist_ok=True)
    terminal = ('<green>{time:HH:mm:ss.SSS}</green> | <level>{level: <7}</level> | '
                '<cyan>{extra[trace]}</cyan> | <level>{extra[summary]}</level>{extra[where]}')
    detail = ('{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} '
              '| pid={process.id} request={extra[request_id]} job={extra[job_id]} session={extra[session_id]} '
              '| {name}:{function}:{line} | {message}{extra[stack]}')
    logger.add(sys.stdout, level=level, backtrace=False, diagnose=False, format=terminal)
    logger.add(directory/'app.log', level=file_level, encoding='utf-8', colorize=False,
               rotation=rotation, retention=retention, backtrace=False, diagnose=False, format=detail)
    handler = InterceptHandler()
    # Application DEBUG is opt-in at each sink. Never turn on verbose third-party payloads.
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True)
    logging.getLogger('backend').setLevel(logging.DEBUG)
    for name in ('uvicorn', 'uvicorn.error', 'uvicorn.access'):
        target = logging.getLogger(name)
        target.handlers = []
        target.propagate = True
    # The middleware already logs one contextual entry per request.
    logging.getLogger('uvicorn.access').disabled = True
    # Routine HTTPX request logs may contain model URL query credentials.
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    logging.getLogger('paramiko').setLevel(logging.WARNING)
