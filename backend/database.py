"""SQLite 기상 데이터 적재 허브 (backend/weather_logs.db).

- 서버 시작 시 init_db()가 DB 파일과 테이블을 자동 생성한다.
- 모든 쿼리는 파라미터 바인딩(?)을 사용해 SQL 인젝션을 막는다.
- 요청마다 연결을 새로 열고 닫아 스레드 간 연결 공유 문제를 피한다.
- timestamp 는 기상청 관측 시각이며, 같은 관측 시각은 한 번만 적재한다(중복 방지).
"""

import sqlite3
from contextlib import contextmanager
from typing import Iterator, List, Tuple

from .config import DB_PATH
from .schemas import WeatherRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS weather_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    temperature REAL    NOT NULL,
    condition   TEXT    NOT NULL,
    timestamp   TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_weather_logs_timestamp ON weather_logs (timestamp);
"""


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with get_connection() as conn:
        conn.executescript(SCHEMA)


def save_weather(temperature: float, condition: str, timestamp: str) -> Tuple[WeatherRecord, bool]:
    """관측 데이터를 적재한다. 같은 timestamp 가 이미 있으면 기존 기록을 돌려준다.

    Returns: (기록, 새로 적재했는지 여부)
    """
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")  # 동시 요청 시 중복 INSERT 방지
        row = conn.execute(
            "SELECT id, temperature, condition, timestamp FROM weather_logs WHERE timestamp = ? LIMIT 1",
            (timestamp,),
        ).fetchone()
        if row:
            return WeatherRecord(**dict(row)), False
        cur = conn.execute(
            "INSERT INTO weather_logs (temperature, condition, timestamp) VALUES (?, ?, ?)",
            (float(temperature), str(condition), timestamp),
        )
        new_id = cur.lastrowid
    return WeatherRecord(id=new_id, temperature=temperature, condition=condition, timestamp=timestamp), True


def list_weather(limit: int = 50) -> List[WeatherRecord]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, temperature, condition, timestamp FROM weather_logs ORDER BY timestamp DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [WeatherRecord(**dict(row)) for row in rows]


def count_weather() -> int:
    with get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM weather_logs").fetchone()[0]
