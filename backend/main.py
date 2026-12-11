"""
myAISky — AI Weather & Agent Monitoring Dashboard (FastAPI 백엔드)

실행 (프로젝트 루트에서):
    run.bat
    또는  uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

구조:
    backend/   API · 기상 수집 · SQLite 적재 (weather_logs.db 자동 생성)
    frontend/  index.html · css · js · images  (/static 경로로 제공)
"""

from contextlib import asynccontextmanager
from datetime import datetime
from typing import List

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import database
from .agent_logs import AGENT_LOGS, add_log
from .config import DB_PATH, FRONTEND_DIR, KMA_SERVICE_KEY, KST
from .schemas import LogEntry, ReportResponse, WeatherRecord, WeatherResponse
from .weather import get_current_weather


def print_run_guide() -> None:
    print(
        "\n"
        "==================== myAISky 실행 안내 ====================\n"
        "  1) 패키지 설치 : pip install -r requirements.txt\n"
        "  2) 로컬 실행   : run.bat  (또는 uvicorn backend.main:app --reload)\n"
        "  3) 샌드박스    : uvicorn backend.main:app --host 0.0.0.0 --port 8000\n"
        "  - 대시보드     : http://127.0.0.1:8000/\n"
        "  - API 문서     : http://127.0.0.1:8000/docs\n"
        f"  - SQLite DB    : {DB_PATH}\n"
        f"  - 기상청 키    : {'설정됨' if KMA_SERVICE_KEY else '미설정 (Open-Meteo 사용)'}\n"
        "===========================================================\n"
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.init_db()
    print_run_guide()
    add_log("INFO", "System", "myAISky 샌드박스 부팅 완료")
    add_log("INFO", "DBAgent", f"SQLite 연결 확인 · 누적 {database.count_weather()}건")
    yield


app = FastAPI(title="myAISky", description="AI Weather & Agent Monitoring Dashboard", lifespan=lifespan)

# 프론트엔드 정적 파일 (CSS/JS/이미지): /static/...
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


# ---------------------------------------------------------------------------
# 페이지
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


# ---------------------------------------------------------------------------
# 기상 데이터
# ---------------------------------------------------------------------------
@app.get("/api/weather", response_model=WeatherResponse, tags=["weather"])
def api_weather() -> WeatherResponse:
    """현재 기상 데이터 조회 (DB에 저장하지 않음)."""
    return get_current_weather()


@app.post("/api/weather/records", response_model=WeatherRecord, status_code=201, tags=["database"])
def api_save_weather() -> WeatherRecord:
    """현재 기상 데이터를 받아와 SQLite(weather_logs)에 적재."""
    w = get_current_weather()
    record = database.insert_weather(w.temperature, w.condition)
    add_log("SUCCESS", "DBAgent", f"weather_logs #{record.id} 적재 ({record.temperature:.1f}°C, {record.condition})")
    return record


@app.get("/api/weather/records", response_model=List[WeatherRecord], tags=["database"])
def api_list_weather(limit: int = Query(50, ge=1, le=500)) -> List[WeatherRecord]:
    """SQLite에 적재된 기상 기록 조회 (최신순)."""
    return database.list_weather(limit)


# ---------------------------------------------------------------------------
# 에이전트 로그 · 리포트
# ---------------------------------------------------------------------------
@app.get("/api/logs", response_model=List[LogEntry], tags=["agent"])
def api_logs() -> List[LogEntry]:
    return list(AGENT_LOGS)


@app.post("/api/report", response_model=ReportResponse, tags=["agent"])
def api_report() -> ReportResponse:
    w = get_current_weather()
    temps = [p.temperature for p in w.trend] or [w.temperature]
    total = database.count_weather()
    summary = (
        f"{w.location} 현재 {w.temperature:.1f}°C ({w.condition}), "
        f"24시간 범위 {min(temps):.1f}~{max(temps):.1f}°C, "
        f"습도 {w.humidity or 0:.0f}%, 풍속 {w.wind_speed or 0:.1f}m/s. "
        f"데이터 출처: {w.source}. DB 누적 기록 {total}건."
    )
    add_log("SUCCESS", "ReportAgent", "기상 요약 리포트 생성 완료")
    return ReportResponse(
        generated_at=datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
        summary=summary,
        records_in_db=total,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=True)
