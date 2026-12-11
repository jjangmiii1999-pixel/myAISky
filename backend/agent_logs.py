"""AI 에이전트 실시간 로그 (메모리 저장, 최근 100건)."""

from collections import deque
from datetime import datetime

from .config import KST
from .schemas import LogEntry

AGENT_LOGS: "deque[LogEntry]" = deque(maxlen=100)


def add_log(level: str, agent: str, message: str) -> None:
    AGENT_LOGS.append(
        LogEntry(
            time=datetime.now(KST).strftime("%H:%M:%S"),
            level=level,
            agent=agent,
            message=message,
        )
    )
