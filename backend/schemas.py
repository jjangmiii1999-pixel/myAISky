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
    source: str  # "KMA" | "Open-Meteo" | "Sample"
    observed_at: str  # "YYYY-MM-DD HH:MM"
    trend: List[TrendPoint]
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
