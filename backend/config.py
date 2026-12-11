"""경로 및 환경 설정.

환경변수는 OS 환경변수 → 프로젝트 루트의 .env 파일 순으로 읽는다.
(.env 는 .gitignore 에 포함되어 인증키가 GitHub에 올라가지 않는다.)
"""

import os
from datetime import timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BACKEND_DIR.parent
FRONTEND_DIR = PROJECT_DIR / "frontend"


def _load_dotenv(path: Path) -> None:
    """의존성 없이 KEY=VALUE 형식의 .env 를 읽는다. 이미 설정된 환경변수는 덮어쓰지 않는다."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(PROJECT_DIR / ".env")

DB_PATH = Path(os.getenv("MYAISKY_DB_PATH", BACKEND_DIR / "weather_logs.db"))

KST = timezone(timedelta(hours=9))

# 관측 지점: 서울 (기상청 격자 기본값 nx=55, ny=127)
LOCATION_NAME = os.getenv("MYAISKY_LOCATION", "서울")
KMA_NX = int(os.getenv("KMA_NX", "55"))
KMA_NY = int(os.getenv("KMA_NY", "127"))
LATITUDE = float(os.getenv("MYAISKY_LAT", "37.5665"))
LONGITUDE = float(os.getenv("MYAISKY_LON", "126.9780"))
KMA_SERVICE_KEY = os.getenv("KMA_SERVICE_KEY", "")

# 기상청 데이터 자동 수집·적재 주기 (초). 0 이하이면 끔.
COLLECT_INTERVAL = int(os.getenv("MYAISKY_COLLECT_INTERVAL", "600"))

HTTP_TIMEOUT = 8  # seconds
