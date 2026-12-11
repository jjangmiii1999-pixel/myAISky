"""
myAISky — AI Weather & Agent Monitoring Dashboard
1교시: FastAPI 미니 백엔드 + 대시보드 UI

실행:
    pip install -r requirements.txt
    uvicorn app:app --reload --host 127.0.0.1 --port 8000      # 로컬
    uvicorn app:app --host 0.0.0.0 --port 8000                 # 샌드박스/컨테이너

기상청 API 사용 시 (선택):
    공공데이터포털(data.go.kr)에서 '기상청_단기예보 조회서비스' 활용 신청 후
    발급받은 인증키(Decoding)를 환경변수 KMA_SERVICE_KEY 로 지정.
    키가 없으면 Open-Meteo(무료, 키 불필요) → 샘플 데이터 순으로 자동 대체.
"""

from __future__ import annotations

import os
import random
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

import requests
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# 기본 설정
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
IMAGES_DIR = BASE_DIR / "images"
KST = timezone(timedelta(hours=9))

# 기본 관측 지점: 서울 (기상청 격자 nx=60, ny=127 / 위경도 37.5665, 126.9780)
LOCATION_NAME = os.getenv("MYAISKY_LOCATION", "서울")
KMA_NX = int(os.getenv("KMA_NX", "60"))
KMA_NY = int(os.getenv("KMA_NY", "127"))
LATITUDE = float(os.getenv("MYAISKY_LAT", "37.5665"))
LONGITUDE = float(os.getenv("MYAISKY_LON", "126.9780"))
KMA_SERVICE_KEY = os.getenv("KMA_SERVICE_KEY", "")

HTTP_TIMEOUT = 5  # seconds


# ---------------------------------------------------------------------------
# 데이터 모델
# ---------------------------------------------------------------------------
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


class LogEntry(BaseModel):
    time: str
    level: str  # INFO | SUCCESS | WARN | ERROR
    agent: str
    message: str


class ReportResponse(BaseModel):
    generated_at: str
    summary: str


# ---------------------------------------------------------------------------
# AI 에이전트 로그 (메모리 저장, 최근 100건)
# ---------------------------------------------------------------------------
AGENT_LOGS: deque[LogEntry] = deque(maxlen=100)


def add_log(level: str, agent: str, message: str) -> None:
    AGENT_LOGS.append(
        LogEntry(
            time=datetime.now(KST).strftime("%H:%M:%S"),
            level=level,
            agent=agent,
            message=message,
        )
    )


# ---------------------------------------------------------------------------
# 기상 데이터 수집
# ---------------------------------------------------------------------------
PTY_LABELS = {  # 기상청 강수형태 코드
    "0": "맑음/구름",
    "1": "비",
    "2": "비/눈",
    "3": "눈",
    "5": "빗방울",
    "6": "빗방울/눈날림",
    "7": "눈날림",
}

WMO_LABELS = {  # Open-Meteo weather_code (WMO)
    0: "맑음",
    1: "대체로 맑음",
    2: "구름 조금",
    3: "흐림",
    45: "안개",
    48: "안개",
    51: "이슬비",
    53: "이슬비",
    55: "이슬비",
    61: "비",
    63: "비",
    65: "강한 비",
    71: "눈",
    73: "눈",
    75: "강한 눈",
    80: "소나기",
    81: "소나기",
    82: "강한 소나기",
    95: "뇌우",
    96: "뇌우/우박",
    99: "뇌우/우박",
}


def fetch_kma_current() -> Optional[dict]:
    """[초안] 기상청 초단기실황(getUltraSrtNcst) 조회.

    - 매시 정각 관측값이 약 40분 이후 제공되므로, 45분 이전이면 한 시간 전 자료를 요청.
    - 카테고리: T1H(기온), REH(습도), WSD(풍속), PTY(강수형태), RN1(1시간 강수량)
    """
    if not KMA_SERVICE_KEY:
        return None

    now = datetime.now(KST)
    base = now if now.minute >= 45 else now - timedelta(hours=1)
    params = {
        "serviceKey": KMA_SERVICE_KEY,
        "pageNo": 1,
        "numOfRows": 10,
        "dataType": "JSON",
        "base_date": base.strftime("%Y%m%d"),
        "base_time": base.strftime("%H00"),
        "nx": KMA_NX,
        "ny": KMA_NY,
    }
    url = "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst"

    try:
        res = requests.get(url, params=params, timeout=HTTP_TIMEOUT)
        res.raise_for_status()
        body = res.json()["response"]
        if body["header"]["resultCode"] != "00":
            add_log("WARN", "WeatherAgent", f"기상청 응답 오류: {body['header']['resultMsg']}")
            return None
        values = {i["category"]: i["obsrValue"] for i in body["body"]["items"]["item"]}
    except (requests.RequestException, KeyError, ValueError) as exc:
        add_log("WARN", "WeatherAgent", f"기상청 API 호출 실패: {exc.__class__.__name__}")
        return None

    return {
        "temperature": float(values["T1H"]),
        "humidity": float(values.get("REH", 0)),
        "wind_speed": float(values.get("WSD", 0)),
        "condition": PTY_LABELS.get(str(values.get("PTY", "0")), "알 수 없음"),
        "source": "KMA",
        "observed_at": base.strftime("%Y-%m-%d %H:00"),
    }


def fetch_open_meteo() -> Optional[dict]:
    """Open-Meteo(무료, 인증키 불필요)에서 현재 날씨 + 전후 12시간 기온 추세 조회."""
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
        "hourly": "temperature_2m",
        "wind_speed_unit": "ms",
        "timezone": "Asia/Seoul",
        "past_hours": 12,
        "forecast_hours": 12,
    }
    try:
        res = requests.get("https://api.open-meteo.com/v1/forecast", params=params, timeout=HTTP_TIMEOUT)
        res.raise_for_status()
        data = res.json()
        cur = data["current"]
        hourly = data["hourly"]
    except (requests.RequestException, KeyError, ValueError) as exc:
        add_log("WARN", "WeatherAgent", f"Open-Meteo 호출 실패: {exc.__class__.__name__}")
        return None

    trend = [
        TrendPoint(time=t[-5:], temperature=temp)
        for t, temp in zip(hourly["time"], hourly["temperature_2m"])
        if temp is not None
    ]
    return {
        "temperature": float(cur["temperature_2m"]),
        "humidity": float(cur["relative_humidity_2m"]),
        "wind_speed": float(cur["wind_speed_10m"]),
        "condition": WMO_LABELS.get(int(cur["weather_code"]), "알 수 없음"),
        "source": "Open-Meteo",
        "observed_at": cur["time"].replace("T", " "),
        "trend": trend,
    }


def sample_weather() -> dict:
    """네트워크가 막힌 샌드박스용 샘플 데이터."""
    now = datetime.now(KST)
    base_temp = 6.0
    trend = []
    for h in range(-12, 12):
        t = now + timedelta(hours=h)
        # 오후 3시 최고, 새벽 최저 형태의 간단한 일교차 곡선
        diurnal = 5 * -((((t.hour - 15) % 24) - 12) / 12) ** 2 + 2.5
        trend.append(TrendPoint(time=t.strftime("%H:00"), temperature=round(base_temp + diurnal, 1)))
    return {
        "temperature": trend[12].temperature,
        "humidity": 55.0,
        "wind_speed": 2.4,
        "condition": "구름 조금",
        "source": "Sample",
        "observed_at": now.strftime("%Y-%m-%d %H:%M"),
        "trend": trend,
    }


def get_current_weather() -> WeatherResponse:
    """기상청 → Open-Meteo → 샘플 순으로 현재 기상 데이터를 가져온다."""
    kma = fetch_kma_current()
    meteo = fetch_open_meteo()

    if kma:
        data = kma
        data["trend"] = meteo["trend"] if meteo else sample_weather()["trend"]
    elif meteo:
        data = meteo
    else:
        data = sample_weather()

    add_log(
        "SUCCESS" if data["source"] != "Sample" else "WARN",
        "WeatherAgent",
        f"[{data['source']}] {LOCATION_NAME} {data['temperature']:.1f}°C, {data['condition']}",
    )
    return WeatherResponse(location=LOCATION_NAME, **data)


# ---------------------------------------------------------------------------
# FastAPI 앱
# ---------------------------------------------------------------------------
def print_run_guide() -> None:
    print(
        "\n"
        "==================== myAISky 실행 안내 ====================\n"
        "  1) 패키지 설치 : pip install -r requirements.txt\n"
        "  2) 로컬 실행   : uvicorn app:app --reload --host 127.0.0.1 --port 8000\n"
        "  3) 샌드박스    : uvicorn app:app --host 0.0.0.0 --port 8000\n"
        "  - 대시보드     : http://127.0.0.1:8000/\n"
        "  - 날씨 API     : http://127.0.0.1:8000/api/weather\n"
        "  - API 문서     : http://127.0.0.1:8000/docs\n"
        f"  - 기상청 키    : {'설정됨' if KMA_SERVICE_KEY else '미설정 (Open-Meteo 사용)'}\n"
        "===========================================================\n"
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    print_run_guide()
    add_log("INFO", "System", "myAISky 샌드박스 부팅 완료")
    add_log("INFO", "Scheduler", "24/7 모니터링 루프 대기 중")
    yield


app = FastAPI(title="myAISky", description="AI Weather & Agent Monitoring Dashboard", lifespan=lifespan)

# 배경 이미지 등 정적 파일: /images/sky.jpg 로 제공 (실행 위치와 무관하게 절대경로 사용)
app.mount("/images", StaticFiles(directory=IMAGES_DIR), name="images")


@app.get("/api/weather", response_model=WeatherResponse)
def api_weather() -> WeatherResponse:
    return get_current_weather()


@app.get("/api/logs", response_model=List[LogEntry])
def api_logs() -> List[LogEntry]:
    return list(AGENT_LOGS)


@app.post("/api/report", response_model=ReportResponse)
def api_report() -> ReportResponse:
    w = get_current_weather()
    temps = [p.temperature for p in w.trend] or [w.temperature]
    summary = (
        f"{w.location} 현재 {w.temperature:.1f}°C ({w.condition}), "
        f"24시간 범위 {min(temps):.1f}~{max(temps):.1f}°C, "
        f"습도 {w.humidity or 0:.0f}%, 풍속 {w.wind_speed or 0:.1f}m/s. "
        f"데이터 출처: {w.source}."
    )
    add_log("SUCCESS", "ReportAgent", "기상 요약 리포트 생성 완료")
    return ReportResponse(generated_at=datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"), summary=summary)


@app.get("/", response_class=HTMLResponse)
def dashboard() -> str:
    return DASHBOARD_HTML


# ---------------------------------------------------------------------------
# 대시보드 HTML
# ---------------------------------------------------------------------------
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>myAISky · AI Weather & Agent Monitoring</title>
<style>
  :root {
    --cream: #F8F5EE;
    --ink: #2E2A24;
    --muted: #8A8276;
    --line: #E7E1D5;
    --accent: #D98E5F;
    --sky: #6F9BC4;
    --charcoal: #24262B;
    --ok: #4CAF7A;
    --warn: #E0A84B;
    --err: #D9665F;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    min-height: 100vh;
    font-family: "Pretendard", "Apple SD Gothic Neo", "Malgun Gothic", system-ui, sans-serif;
    color: var(--ink);
    background-image: url('/images/sky.jpg');
    background-size: cover;
    background-position: center;
    background-attachment: fixed;
    background-color: #9DB9D3;
    padding: 40px 20px;
  }
  .container {
    max-width: 1200px;
    margin: 0 auto;
    background: rgba(248, 245, 238, 0.94);
    border-radius: 24px;
    box-shadow: 0 20px 60px rgba(30, 40, 60, 0.25), 0 2px 8px rgba(30, 40, 60, 0.08);
    padding: 32px 36px 36px;
    backdrop-filter: blur(6px);
  }

  /* Header */
  header { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: 28px; }
  h1 { font-size: 34px; font-weight: 800; letter-spacing: -0.5px; }
  h1 span { color: var(--sky); }
  .subtitle { color: var(--muted); font-size: 14px; margin-top: 4px; letter-spacing: 0.2px; }
  .badge {
    display: inline-flex; align-items: center; gap: 8px;
    background: #fff; border: 1px solid var(--line); border-radius: 999px;
    padding: 8px 14px; font-size: 13px; font-weight: 600; white-space: nowrap;
    box-shadow: 0 2px 6px rgba(0,0,0,0.05);
  }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--ok); position: relative; }
  .dot::after {
    content: ""; position: absolute; inset: 0; border-radius: 50%; background: var(--ok);
    animation: pulse 1.8s ease-out infinite;
  }
  @keyframes pulse { from { transform: scale(1); opacity: .7; } to { transform: scale(2.6); opacity: 0; } }

  /* Cards */
  .card { background: #fff; border: 1px solid var(--line); border-radius: 18px; padding: 20px 22px; box-shadow: 0 4px 14px rgba(60,50,30,0.05); }
  .card h2 { font-size: 15px; font-weight: 700; margin-bottom: 14px; display: flex; justify-content: space-between; align-items: center; }
  .card h2 small { font-weight: 500; color: var(--muted); font-size: 12px; }

  .stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin-bottom: 20px; }
  .stat .label { font-size: 12px; color: var(--muted); font-weight: 600; }
  .stat .value { font-size: 28px; font-weight: 800; margin-top: 6px; font-variant-numeric: tabular-nums; }
  .stat .value small { font-size: 14px; color: var(--muted); font-weight: 600; margin-left: 2px; }
  .stat .sub { font-size: 12px; color: var(--muted); margin-top: 4px; }

  .main { display: grid; grid-template-columns: 1.4fr 1fr; gap: 20px; margin-bottom: 20px; }
  .left { display: flex; flex-direction: column; gap: 20px; }

  .analysis { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
  .analysis div { background: var(--cream); border-radius: 12px; padding: 12px 14px; }
  .analysis dt { font-size: 11px; color: var(--muted); font-weight: 600; }
  .analysis dd { font-size: 16px; font-weight: 700; margin-top: 4px; }
  .insight { margin-top: 14px; font-size: 13px; line-height: 1.6; color: #5A5348; background: #FBF3E9; border-left: 3px solid var(--accent); padding: 10px 12px; border-radius: 6px; }

  #chart { width: 100%; height: 200px; display: block; }
  #chart text { font-size: 10px; fill: var(--muted); }

  /* Log panel */
  .logs { background: var(--charcoal); color: #D7D9DE; border-radius: 18px; padding: 20px 22px; display: flex; flex-direction: column; box-shadow: 0 8px 24px rgba(0,0,0,0.18); min-height: 420px; }
  .logs h2 { font-size: 15px; color: #fff; margin-bottom: 14px; display: flex; justify-content: space-between; }
  .logs h2 small { color: #8C9099; font-weight: 500; font-size: 12px; }
  #log-list { flex: 1; overflow-y: auto; font-family: "JetBrains Mono", Consolas, monospace; font-size: 12px; line-height: 1.7; max-height: 440px; }
  .log-line { padding: 3px 0; border-bottom: 1px solid rgba(255,255,255,0.04); }
  .log-line .t { color: #6E737D; }
  .log-line .a { color: #8FB8E0; }
  .lv-INFO { color: #9AA0AA; } .lv-SUCCESS { color: var(--ok); } .lv-WARN { color: var(--warn); } .lv-ERROR { color: var(--err); }

  /* Control panel */
  .controls { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .btn { border: none; border-radius: 12px; padding: 12px 20px; font-size: 14px; font-weight: 700; cursor: pointer; transition: transform .1s, box-shadow .2s, opacity .2s; font-family: inherit; }
  .btn:hover { transform: translateY(-1px); box-shadow: 0 6px 14px rgba(0,0,0,0.12); }
  .btn:disabled { opacity: .55; cursor: wait; transform: none; }
  .btn-primary { background: var(--sky); color: #fff; }
  .btn-secondary { background: var(--accent); color: #fff; }
  .control-status { font-size: 13px; color: var(--muted); margin-left: auto; }
  #report { margin-top: 14px; font-size: 14px; line-height: 1.6; display: none; background: var(--cream); padding: 12px 14px; border-radius: 10px; }

  @media (max-width: 900px) {
    .stats { grid-template-columns: repeat(2, 1fr); }
    .main { grid-template-columns: 1fr; }
    header { flex-direction: column; }
  }
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>my<span>AI</span>Sky</h1>
      <p class="subtitle">AI Weather &amp; Agent Monitoring Dashboard</p>
    </div>
    <div class="badge"><span class="dot"></span>24/7 Sandbox Active</div>
  </header>

  <!-- 상단 통계 카드 -->
  <section class="stats">
    <div class="card stat"><div class="label">현재 기온</div><div class="value" id="s-temp">--<small>°C</small></div><div class="sub" id="s-cond">-</div></div>
    <div class="card stat"><div class="label">습도</div><div class="value" id="s-hum">--<small>%</small></div><div class="sub">상대습도</div></div>
    <div class="card stat"><div class="label">풍속</div><div class="value" id="s-wind">--<small>m/s</small></div><div class="sub">지상 10m</div></div>
    <div class="card stat"><div class="label">데이터 소스</div><div class="value" id="s-src" style="font-size:22px">-</div><div class="sub" id="s-time">-</div></div>
  </section>

  <!-- 메인 2분할 -->
  <section class="main">
    <div class="left">
      <div class="card">
        <h2>실시간 기상 데이터 분석 <small id="loc">-</small></h2>
        <dl class="analysis">
          <div><dt>24h 최고</dt><dd id="a-max">-</dd></div>
          <div><dt>24h 최저</dt><dd id="a-min">-</dd></div>
          <div><dt>일교차</dt><dd id="a-range">-</dd></div>
        </dl>
        <p class="insight" id="insight">데이터를 불러오는 중입니다…</p>
      </div>
      <div class="card">
        <h2>온도 트렌드 <small>전후 12시간</small></h2>
        <svg id="chart" viewBox="0 0 600 200" preserveAspectRatio="none"></svg>
      </div>
    </div>

    <aside class="logs">
      <h2>AI 에이전트 실시간 로그 <small id="log-count">0 events</small></h2>
      <div id="log-list"></div>
    </aside>
  </section>

  <!-- 하단 수동 제어 패널 -->
  <section class="card">
    <h2>Manual Control Panel <small>수동 제어</small></h2>
    <div class="controls">
      <button class="btn btn-primary" id="btn-sync">⟳ 데이터 동기화</button>
      <button class="btn btn-secondary" id="btn-report">✎ 리포트 생성</button>
      <span class="control-status" id="ctrl-status">대기 중</span>
    </div>
    <div id="report"></div>
  </section>
</div>

<script>
const $ = (id) => document.getElementById(id);

function renderChart(trend) {
  const svg = $("chart");
  if (!trend.length) { svg.innerHTML = ""; return; }
  const W = 600, H = 200, padX = 30, padY = 24;
  const temps = trend.map(p => p.temperature);
  const min = Math.min(...temps) - 1, max = Math.max(...temps) + 1;
  const x = i => padX + (i * (W - padX * 2)) / Math.max(trend.length - 1, 1);
  const y = t => H - padY - ((t - min) / (max - min)) * (H - padY * 2);
  const pts = trend.map((p, i) => `${x(i)},${y(p.temperature)}`).join(" ");
  const area = `${x(0)},${H - padY} ${pts} ${x(trend.length - 1)},${H - padY}`;
  const nowIdx = Math.floor(trend.length / 2);
  let labels = "";
  trend.forEach((p, i) => {
    if (i % 4 === 0) labels += `<text x="${x(i)}" y="${H - 6}" text-anchor="middle">${p.time}</text>`;
  });
  svg.innerHTML = `
    <defs><linearGradient id="g" x1="0" x2="0" y1="0" y2="1">
      <stop offset="0%" stop-color="#6F9BC4" stop-opacity="0.35"/><stop offset="100%" stop-color="#6F9BC4" stop-opacity="0"/>
    </linearGradient></defs>
    <polygon points="${area}" fill="url(#g)"/>
    <polyline points="${pts}" fill="none" stroke="#6F9BC4" stroke-width="2.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
    <line x1="${x(nowIdx)}" x2="${x(nowIdx)}" y1="${padY - 10}" y2="${H - padY}" stroke="#D98E5F" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>
    <text x="${x(nowIdx)}" y="${padY - 12}" text-anchor="middle" style="fill:#D98E5F;font-weight:700">NOW</text>
    <text x="4" y="${y(max - 1) + 4}">${(max - 1).toFixed(0)}°</text>
    <text x="4" y="${y(min + 1) + 4}">${(min + 1).toFixed(0)}°</text>
    ${labels}`;
}

function renderWeather(w) {
  $("s-temp").innerHTML = `${w.temperature.toFixed(1)}<small>°C</small>`;
  $("s-cond").textContent = w.condition;
  $("s-hum").innerHTML = `${w.humidity != null ? w.humidity.toFixed(0) : "--"}<small>%</small>`;
  $("s-wind").innerHTML = `${w.wind_speed != null ? w.wind_speed.toFixed(1) : "--"}<small>m/s</small>`;
  $("s-src").textContent = w.source;
  $("s-time").textContent = `관측 ${w.observed_at}`;
  $("loc").textContent = w.location;

  const temps = w.trend.map(p => p.temperature);
  if (temps.length) {
    const mx = Math.max(...temps), mn = Math.min(...temps);
    $("a-max").textContent = `${mx.toFixed(1)}°C`;
    $("a-min").textContent = `${mn.toFixed(1)}°C`;
    $("a-range").textContent = `${(mx - mn).toFixed(1)}°C`;
    const next = temps.slice(Math.floor(temps.length / 2));
    const dir = next[next.length - 1] - w.temperature;
    const trendTxt = Math.abs(dir) < 1 ? "큰 변화 없이 유지될" : dir > 0 ? `약 ${dir.toFixed(1)}°C 오를` : `약 ${Math.abs(dir).toFixed(1)}°C 내려갈`;
    const tip = (mx - mn) >= 10 ? " 일교차가 크니 겉옷을 챙기세요." : "";
    $("insight").textContent = `현재 ${w.location}은(는) ${w.condition}, ${w.temperature.toFixed(1)}°C입니다. 앞으로 12시간 동안 기온은 ${trendTxt} 것으로 보입니다.${tip}`;
  }
  renderChart(w.trend);
}

async function loadLogs() {
  const res = await fetch("/api/logs");
  const logs = await res.json();
  $("log-list").innerHTML = logs.slice().reverse().map(l =>
    `<div class="log-line"><span class="t">${l.time}</span> <span class="lv-${l.level}">[${l.level}]</span> <span class="a">${l.agent}</span> ${l.message}</div>`
  ).join("");
  $("log-count").textContent = `${logs.length} events`;
}

async function syncWeather() {
  const btn = $("btn-sync");
  btn.disabled = true; $("ctrl-status").textContent = "기상 데이터 동기화 중…";
  try {
    const res = await fetch("/api/weather");
    renderWeather(await res.json());
    $("ctrl-status").textContent = `마지막 동기화 ${new Date().toLocaleTimeString("ko-KR")}`;
  } catch (e) {
    $("ctrl-status").textContent = "동기화 실패";
  } finally {
    btn.disabled = false; loadLogs();
  }
}

async function generateReport() {
  const btn = $("btn-report");
  btn.disabled = true; $("ctrl-status").textContent = "리포트 생성 중…";
  try {
    const res = await fetch("/api/report", { method: "POST" });
    const r = await res.json();
    $("report").style.display = "block";
    $("report").innerHTML = `<strong>📄 리포트 · ${r.generated_at}</strong><br>${r.summary}`;
    $("ctrl-status").textContent = "리포트 생성 완료";
  } catch (e) {
    $("ctrl-status").textContent = "리포트 생성 실패";
  } finally {
    btn.disabled = false; loadLogs();
  }
}

$("btn-sync").addEventListener("click", syncWeather);
$("btn-report").addEventListener("click", generateReport);
syncWeather();
setInterval(loadLogs, 5000);
setInterval(syncWeather, 10 * 60 * 1000);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    # python app.py 로 실행해도 동작하도록 지원
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
