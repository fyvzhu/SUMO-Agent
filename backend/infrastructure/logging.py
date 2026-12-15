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
    text = re.sub(r'(?i)((?:api[_-]?key|password|authorization)\s*[=:]\s*)[^\s,;]+',
                  r'\1[redacted]', text)
    return re.sub(r'(://)[^/\s:@]+:[^/\s@]+@', r'\1[redacted]@', text)


class InterceptHandler(logging.Handler):
    def emit(self, record):
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = inspect.currentframe(), 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, redact(record.getMessage()))


def configure_logging(level='INFO', log_dir=None, rotation='10 MB', retention='7 days'):
    # Idempotent under repeated lifespan entry and Windows development reload.
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8',errors='backslashreplace',line_buffering=True)
    logger.remove()
    logger.configure(extra={'request_id': '-', 'job_id': '-', 'session_id':'-'})
    def scrub(record):
        record['message'] = redact(record['message'])
        if record['exception']:
            exception = record['exception']
            record['message'] += '\n' + redact(''.join(traceback.format_exception(*exception)))
            record['exception'] = None
        return True
    directory = (Path(log_dir) if log_dir is not None else
                 Path(os.environ['LOG_DIR']) if os.environ.get('LOG_DIR') else Path(__file__).resolve().parents[1] / 'log')
    directory.mkdir(parents=True, exist_ok=True)
    fmt = ('<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> '
           '| pid={process.id} request={extra[request_id]} job={extra[job_id]} session={extra[session_id]} | {name}:{function}:{line} | {message}')
    logger.add(sys.stdout, level=level, backtrace=False, diagnose=False, filter=scrub, format=fmt)
    logger.add(directory/'app.log', level=level, encoding='utf-8', colorize=False,
               rotation=rotation, retention=retention, backtrace=False, diagnose=False, filter=scrub, format=fmt)
    handler = InterceptHandler()
    logging.basicConfig(handlers=[handler], level=level, force=True)
    for name in ('uvicorn', 'uvicorn.error', 'uvicorn.access'):
        target = logging.getLogger(name)
        target.handlers = []
        target.propagate = True
    # The middleware already logs one contextual entry per request.
    logging.getLogger('uvicorn.access').disabled = True
    # Routine HTTPX request logs may contain model URL query credentials.
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
