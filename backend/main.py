"""
myAISky — AI Weather & Agent Monitoring Dashboard (FastAPI 백엔드)

실행 (프로젝트 루트에서):
    run.bat
    또는  uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

기상청 인증키:
    프로젝트 루트 .env 파일(Git 제외) 또는 환경변수 KMA_SERVICE_KEY 로 설정.

데이터 흐름 (데이터 소스: Korea Meteorological Administration (KMA) 단일):
    기상청 초단기실황/예보 → /api/weather 응답 → SQLite weather_logs 자동 적재
    (서버가 켜져 있는 동안 MYAISKY_COLLECT_INTERVAL 초마다 백그라운드에서도 수집·적재)
"""

import asyncio
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from typing import List, Optional, Tuple

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import database
from .agent_logs import AGENT_LOGS, add_log
from .config import COLLECT_INTERVAL, DB_PATH, FRONTEND_DIR, KMA_NX, KMA_NY, KMA_SERVICE_KEY, KST
from .schemas import LogEntry, ReportResponse, SaveResult, WeatherRecord, WeatherResponse
from .weather import get_current_weather


# ---------------------------------------------------------------------------
# 수집 → 적재
# ---------------------------------------------------------------------------
def collect_and_store() -> Tuple[Optional[WeatherResponse], bool]:
    """기상청 현재 날씨를 가져와 SQLite에 적재한다.

    - timestamp 는 기상청 관측 시각(매시 정각)이므로 같은 시각은 한 번만 저장된다.
    - 기상청 호출이 실패해 지난 데이터(stale)를 보여줄 때는 적재하지 않는다.
    Returns: (날씨 또는 None, 이번 호출에서 새로 적재했는지)
    """
    weather = get_current_weather()
    if weather is None or weather.stale:
        return weather, False

    timestamp = f"{weather.observed_at}:00"
    try:
        record, created = database.save_weather(weather.temperature, weather.condition, timestamp)
    except sqlite3.Error as exc:  # DB 잠금 등으로 적재만 실패해도 날씨 응답은 돌려준다
        add_log("ERROR", "DBAgent", f"weather_logs 적재 실패: {exc.__class__.__name__}")
        return weather, False
    if created:
        add_log("SUCCESS", "DBAgent", f"weather_logs #{record.id} 적재 · {record.timestamp} {record.temperature:.1f}°C {record.condition}")
    weather.saved_record = record
    return weather, created


async def collector_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(collect_and_store)
        except Exception as exc:  # 수집 실패가 서버를 멈추지 않도록
            add_log("ERROR", "Scheduler", f"자동 수집 실패: {exc.__class__.__name__}")
        await asyncio.sleep(COLLECT_INTERVAL)


def print_run_guide() -> None:
    print(
        "\n"
        "==================== myAISky 실행 안내 ====================\n"
        "  - 로컬 실행    : run.bat  (또는 uvicorn backend.main:app --reload)\n"
        "  - 샌드박스     : uvicorn backend.main:app --host 0.0.0.0 --port 8000\n"
        "  - 대시보드     : http://127.0.0.1:8000/\n"
        "  - API 문서     : http://127.0.0.1:8000/docs\n"
        f"  - SQLite DB    : {DB_PATH}\n"
        f"  - 기상청 키    : {'설정됨' if KMA_SERVICE_KEY else '미설정 (.env 에 KMA_SERVICE_KEY 필요)'}\n"
        f"  - 관측 격자    : nx={KMA_NX}, ny={KMA_NY}\n"
        f"  - 자동 수집    : {f'{COLLECT_INTERVAL}초마다' if COLLECT_INTERVAL > 0 else '꺼짐'}\n"
        "===========================================================\n"
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.init_db()
    print_run_guide()
    add_log("INFO", "System", "myAISky 샌드박스 부팅 완료")
    add_log("INFO", "DBAgent", f"SQLite 연결 확인 · 누적 {database.count_weather()}건")

    task: Optional[asyncio.Task] = None
    if KMA_SERVICE_KEY and COLLECT_INTERVAL > 0:
        add_log("INFO", "Scheduler", f"기상청 자동 수집 시작 · {COLLECT_INTERVAL // 60}분 간격")
        task = asyncio.create_task(collector_loop())
    elif not KMA_SERVICE_KEY:
        add_log("WARN", "Scheduler", "KMA_SERVICE_KEY 미설정 · 자동 적재 비활성")
    yield
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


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
    """기상청(KMA) 초단기실황 조회 + SQLite 자동 적재(관측 시각당 1건).

    기상청 호출이 실패하면 마지막 기상청 데이터(메모리 → SQLite 최근 기록)를 stale=true 로 반환하고,
    그것도 없으면 503. stale 데이터는 다시 적재하지 않는다.
    """
    weather, _ = collect_and_store()
    if weather is None:
        raise HTTPException(status_code=503, detail="기상청(KMA) 데이터를 받지 못했습니다.")
    return weather


@app.post(
    "/api/weather/records",
    response_model=SaveResult,
    status_code=201,
    responses={200: {"description": "같은 관측 시각 기록이 이미 있음 (created=false)"}, 503: {"description": "기상청 데이터 수신 실패"}},
    tags=["database"],
)
def api_save_weather(response: Response) -> SaveResult:
    """지금 즉시 기상청 데이터를 수집해 적재. 같은 관측 시각 기록이 이미 있으면 중복 저장하지 않는다."""
    weather, created = collect_and_store()
    if weather is None or weather.saved_record is None:
        add_log("WARN", "DBAgent", "기상청(KMA) 데이터를 받지 못해 적재를 건너뜀")
        raise HTTPException(status_code=503, detail="기상청 데이터를 받지 못해 적재하지 않았습니다.")
    if not created:
        response.status_code = 200
    return SaveResult(created=created, record=weather.saved_record)


@app.get("/api/weather/records", response_model=List[WeatherRecord], tags=["database"])
def api_list_weather(response: Response, limit: int = Query(50, ge=1, le=500)) -> List[WeatherRecord]:
    """SQLite에 적재된 기상 기록 조회 (최신 관측순). 전체 건수는 X-Total-Count 헤더."""
    response.headers["X-Total-Count"] = str(database.count_weather())
    return database.list_weather(limit)


# ---------------------------------------------------------------------------
# 에이전트 로그 · 리포트
# ---------------------------------------------------------------------------
@app.get("/api/logs", response_model=List[LogEntry], tags=["agent"])
def api_logs() -> List[LogEntry]:
    return list(AGENT_LOGS)


@app.post("/api/report", response_model=ReportResponse, tags=["agent"])
def api_report() -> ReportResponse:
    w, _ = collect_and_store()
    if w is None:
        raise HTTPException(status_code=503, detail="기상청(KMA) 데이터를 받지 못했습니다.")
    temps = [p.temperature for p in w.trend] or [w.temperature]
    total = database.count_weather()
    next_txt = ""
    if w.forecast:
        f = w.forecast[-1]
        next_txt = f" {f.time}까지 {f.temperature:.1f}°C, {f.condition} 예상."
    summary = (
        f"{w.location} 현재 {w.temperature:.1f}°C ({w.condition}, 관측 {w.observed_at}), "
        f"전후 6시간 범위 {min(temps):.1f}~{max(temps):.1f}°C, "
        f"습도 {w.humidity or 0:.0f}%, 풍속 {w.wind_speed or 0:.1f}m/s.{next_txt} "
        f"데이터 출처: {w.source}{' (지연 데이터)' if w.stale else ''}. DB 누적 기록 {total}건."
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
