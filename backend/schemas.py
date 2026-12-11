"""API 요청/응답 모델."""

from typing import List, Optional

from pydantic import BaseModel


class TrendPoint(BaseModel):
    time: str  # "HH:MM"
    temperature: float


class ForecastPoint(BaseModel):
    """기상청 초단기예보 시간별 항목."""

    time: str  # "HH:MM"
    temperature: float
    condition: str
    icon: str


class WeatherRecord(BaseModel):
    """SQLite weather_logs 테이블의 한 행."""

    id: int
    temperature: float
    condition: str
    timestamp: str


class WeatherResponse(BaseModel):
    location: str
    grid: Optional[str] = None  # "nx=55, ny=127"
    temperature: float
    humidity: Optional[float] = None
    wind_speed: Optional[float] = None  # m/s
    rain_1h: Optional[float] = None  # mm
    condition: str
    icon: str
    source: str  # "Korea Meteorological Administration (KMA)"
    observed_at: str  # "YYYY-MM-DD HH:MM"
    stale: bool = False  # True 면 기상청 호출 실패로 마지막 성공 데이터를 보여주는 중
    trend: List[TrendPoint]  # 지난 관측 + 현재 + 향후 예보
    trend_now_index: int = 0  # trend 에서 현재 관측값의 위치
    forecast: List[ForecastPoint] = []
    saved_record: Optional[WeatherRecord] = None  # 이번 조회로 DB에 적재된(또는 이미 있던) 기록


class SaveResult(BaseModel):
    created: bool  # False 이면 같은 관측 시각 기록이 이미 있어 중복 적재하지 않음
    record: WeatherRecord


class LogEntry(BaseModel):
    time: str
    level: str  # INFO | SUCCESS | WARN | ERROR
    agent: str
    message: str


class ReportResponse(BaseModel):
    generated_at: str
    summary: str
    records_in_db: int
