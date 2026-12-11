"""경로 및 환경 설정."""

import os
from datetime import timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BACKEND_DIR.parent
FRONTEND_DIR = PROJECT_DIR / "frontend"
DB_PATH = Path(os.getenv("MYAISKY_DB_PATH", BACKEND_DIR / "weather_logs.db"))

KST = timezone(timedelta(hours=9))

# 기본 관측 지점: 서울 (기상청 격자 nx=60, ny=127 / 위경도 37.5665, 126.9780)
LOCATION_NAME = os.getenv("MYAISKY_LOCATION", "서울")
KMA_NX = int(os.getenv("KMA_NX", "60"))
KMA_NY = int(os.getenv("KMA_NY", "127"))
LATITUDE = float(os.getenv("MYAISKY_LAT", "37.5665"))
LONGITUDE = float(os.getenv("MYAISKY_LON", "126.9780"))
KMA_SERVICE_KEY = os.getenv("KMA_SERVICE_KEY", "")

HTTP_TIMEOUT = 5  # seconds
