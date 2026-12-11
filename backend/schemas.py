"""API 요청/응답 모델."""

from typing import List, Optional

from pydantic import BaseModel


class TrendPoint(BaseModel):
    time: str  # "HH:MM"
    temperature: float


class WeatherResponse(BaseModel):
    location: str
    temperature: float
    humidity: Optional[float] = None
    wind_speed: Optional[float] = None  # m/s
    condition: str
    source: str  # "KMA" | "Open-Meteo" | "Sample"
    observed_at: str
    trend: List[TrendPoint]


class WeatherRecord(BaseModel):
    """SQLite weather_logs 테이블의 한 행."""

    id: int
    temperature: float
    condition: str
    timestamp: str


class LogEntry(BaseModel):
    time: str
    level: str  # INFO | SUCCESS | WARN | ERROR
    agent: str
    message: str


class ReportResponse(BaseModel):
    generated_at: str
    summary: str
    records_in_db: int
