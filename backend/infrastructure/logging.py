"""One terminal sink for application, Python logging and ASGI logs."""
import logging
import re
import sys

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
        logger.opt(exception=record.exc_info).log(level, redact(record.getMessage()))


def configure_logging(level='INFO'):
    # Idempotent under repeated lifespan entry and Windows development reload.
    logger.remove()
    logger.configure(extra={'request_id': '-', 'job_id': '-', 'session_id':'-'})
    def scrub(record):
        record['message'] = redact(record['message'])
        return True
    logger.add(sys.stderr, level=level, backtrace=False, diagnose=False, filter=scrub,
        format='<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> '
               '| request={extra[request_id]} job={extra[job_id]} session={extra[session_id]} | {name}:{function}:{line} | {message}')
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
