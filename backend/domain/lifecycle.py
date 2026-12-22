"""A single clock and task restoration boundary for turns, uploads and job events."""

import time
from calendar import monthrange
from datetime import datetime
from backend.infrastructure.logging import logger


SESSION_IDLE_MONTHS = 6


def expired(session, now):
    if session.closed_at is not None:
        return True
    # Add calendar months in server local time, clamping e.g. Aug 31 to Feb 28/29.
    last = datetime.fromtimestamp(session.last_activity_at)
    years, month = divmod(last.month - 1 + SESSION_IDLE_MONTHS, 12)
    year, month = last.year + years, month + 1
    day = min(last.day, monthrange(year, month)[1])
    return now > last.replace(year=year, month=month, day=day).timestamp()


def prepare_session(state, now=None):
    now = time.time() if now is None else now
    session = state.current_session()
    if session is None:
        state.start_session()
    elif expired(session, now):
        state.expire_session(now)
        logger.bind(session_id=state.current_session_id).info(
            '[会话切换] 原会话已关闭或空闲超时，已启用新会话，空闲 {:.0f} 秒。',
            now - session.last_activity_at)
    else:
        session.last_activity_at = now
