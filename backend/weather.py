"""기상 데이터 수집.

우선순위: 기상청 초단기실황/초단기예보 → Open-Meteo → 샘플 데이터.
- 기온·습도·풍속·강수형태·1시간 강수량: 초단기실황(getUltraSrtNcst)
- 하늘상태(맑음/구름많음/흐림)와 향후 6시간 예보: 초단기예보(getUltraSrtFcst)
  (초단기실황에는 하늘상태 항목이 없어서 함께 조회한다)
- 24시간 기온 추이 차트: Open-Meteo 시간별 기온 (향후 구간은 기상청 예보값으로 덮어씀)
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import requests

from .agent_logs import add_log
from .config import (
    HTTP_TIMEOUT,
    KMA_NX,
    KMA_NY,
    KMA_SERVICE_KEY,
    KST,
    LATITUDE,
    LOCATION_NAME,
    LONGITUDE,
)
from .schemas import ForecastPoint, TrendPoint, WeatherResponse

KMA_BASE_URL = "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/"

PTY_LABELS = {  # 기상청 강수형태 코드
    "1": "비",
    "2": "비/눈",
    "3": "눈",
    "5": "빗방울",
    "6": "빗방울/눈날림",
    "7": "눈날림",
}
SKY_LABELS = {"1": "맑음", "3": "구름많음", "4": "흐림"}  # 기상청 하늘상태 코드

WMO_LABELS = {  # Open-Meteo weather_code (WMO)
    0: "맑음", 1: "맑음", 2: "구름많음", 3: "흐림",
    45: "안개", 48: "안개",
    51: "빗방울", 53: "빗방울", 55: "빗방울",
    61: "비", 63: "비", 65: "비",
    71: "눈", 73: "눈", 75: "눈",
    80: "비", 81: "비", 82: "비",
    95: "뇌우", 96: "뇌우", 99: "뇌우",
}

ICONS = {
    "맑음": "☀️", "구름많음": "⛅", "흐림": "☁️", "안개": "🌫️", "뇌우": "⛈️",
    "비": "🌧️", "비/눈": "🌨️", "눈": "❄️",
    "빗방울": "🌦️", "빗방울/눈날림": "🌨️", "눈날림": "🌨️",
}


def weather_icon(condition: str, hour: int) -> str:
    if condition == "맑음" and (hour < 6 or hour >= 18):
        return "🌙"
    return ICONS.get(condition, "🌡️")


def kma_condition(pty: Optional[str], sky: Optional[str]) -> str:
    """강수가 있으면 강수형태, 없으면 하늘상태로 날씨 상태를 정한다."""
    if pty and pty != "0":
        return PTY_LABELS.get(pty, "강수")
    return SKY_LABELS.get(sky or "", "강수 없음")


def _to_float(value, default: Optional[float] = None) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default  # 예: RN1 "강수없음"


# ---------------------------------------------------------------------------
# 기상청 Open API
# ---------------------------------------------------------------------------
class KmaError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code} {message}")
        self.code = code


def _kma_call(operation: str, base: datetime, base_time: str, rows: int) -> List[dict]:
    params = {
        "serviceKey": KMA_SERVICE_KEY,
        "pageNo": 1,
        "numOfRows": rows,
        "dataType": "JSON",
        "base_date": base.strftime("%Y%m%d"),
        "base_time": base_time,
        "nx": KMA_NX,
        "ny": KMA_NY,
    }
    res = requests.get(KMA_BASE_URL + operation, params=params, timeout=HTTP_TIMEOUT)
    res.raise_for_status()
    try:
        body = res.json()["response"]
    except ValueError:
        # 인증키 오류 등은 JSON 대신 XML로 응답한다
        raise KmaError("XML", "인증키 또는 요청 형식 오류") from None
    header = body["header"]
    if header["resultCode"] != "00":
        raise KmaError(header["resultCode"], header["resultMsg"])
    return body["body"]["items"]["item"]


def _kma_with_fallback(operation: str, bases: List[Tuple[datetime, str]], rows: int) -> List[dict]:
    """발표 직후 자료가 아직 없으면(03 NO_DATA) 한 단계 이전 발표 시각으로 다시 요청."""
    last_exc: Optional[Exception] = None
    for base, base_time in bases:
        try:
            return _kma_call(operation, base, base_time, rows)
        except KmaError as exc:
            last_exc = exc
            if exc.code != "03":
                break
    raise last_exc  # type: ignore[misc]


def fetch_kma_ultra_ncst() -> Dict[str, str]:
    """초단기실황: 매시 정각 관측, 약 매시 40분 이후 제공."""
    now = datetime.now(KST)
    base = now if now.minute >= 45 else now - timedelta(hours=1)
    bases = [(base, base.strftime("%H00")), (base - timedelta(hours=1), (base - timedelta(hours=1)).strftime("%H00"))]
    items = _kma_with_fallback("getUltraSrtNcst", bases, rows=10)
    values = {i["category"]: i["obsrValue"] for i in items}
    values["_base"] = items[0]["baseDate"] + items[0]["baseTime"]
    return values


def fetch_kma_ultra_fcst() -> List[Dict[str, str]]:
    """초단기예보: 매시 30분 발표, 약 45분 이후 제공. 향후 6시간 시간별 예보."""
    now = datetime.now(KST)
    base = now if now.minute >= 45 else now - timedelta(hours=1)
    bases = [(base, base.strftime("%H30")), (base - timedelta(hours=1), (base - timedelta(hours=1)).strftime("%H30"))]
    items = _kma_with_fallback("getUltraSrtFcst", bases, rows=60)
    slots: Dict[str, Dict[str, str]] = defaultdict(dict)
    for i in items:
        key = i["fcstDate"] + i["fcstTime"]
        slots[key][i["category"]] = i["fcstValue"]
        slots[key]["_at"] = key
    return [slots[k] for k in sorted(slots)]


def fetch_kma_current() -> Optional[dict]:
    """기상청 초단기실황 + 초단기예보로 현재 날씨를 만든다. 키가 없거나 실패하면 None."""
    if not KMA_SERVICE_KEY:
        return None

    try:
        ncst = fetch_kma_ultra_ncst()
    except (requests.RequestException, KmaError, KeyError, IndexError, TypeError) as exc:
        add_log("WARN", "WeatherAgent", f"기상청 초단기실황 실패: {exc if isinstance(exc, KmaError) else exc.__class__.__name__}")
        return None

    try:
        fcst = fetch_kma_ultra_fcst()
    except (requests.RequestException, KmaError, KeyError, IndexError, TypeError) as exc:
        add_log("WARN", "WeatherAgent", f"기상청 초단기예보 실패(하늘상태 생략): {exc if isinstance(exc, KmaError) else exc.__class__.__name__}")
        fcst = []

    observed = datetime.strptime(ncst["_base"], "%Y%m%d%H%M").replace(tzinfo=KST)
    sky_now = fcst[0].get("SKY") if fcst else None
    condition = kma_condition(ncst.get("PTY"), sky_now)

    forecast = []
    for slot in fcst:
        at = datetime.strptime(slot["_at"], "%Y%m%d%H%M")
        temp = _to_float(slot.get("T1H"))
        if temp is None:
            continue
        cond = kma_condition(slot.get("PTY"), slot.get("SKY"))
        forecast.append(ForecastPoint(time=at.strftime("%H:%M"), temperature=temp, condition=cond, icon=weather_icon(cond, at.hour)))

    return {
        "temperature": float(ncst["T1H"]),
        "humidity": _to_float(ncst.get("REH")),
        "wind_speed": _to_float(ncst.get("WSD")),
        "rain_1h": _to_float(ncst.get("RN1"), 0.0),
        "condition": condition,
        "icon": weather_icon(condition, observed.hour),
        "source": "KMA",
        "grid": f"nx={KMA_NX}, ny={KMA_NY}",
        "observed_at": observed.strftime("%Y-%m-%d %H:%M"),
        "forecast": forecast,
    }


# ---------------------------------------------------------------------------
# 보조 데이터 소스
# ---------------------------------------------------------------------------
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
        trend = [
            TrendPoint(time=t[-5:], temperature=temp)
            for t, temp in zip(hourly["time"], hourly["temperature_2m"])
            if temp is not None
        ]
        observed = datetime.fromisoformat(cur["time"])
        condition = WMO_LABELS.get(int(cur["weather_code"]), "흐림")
        return {
            "temperature": float(cur["temperature_2m"]),
            "humidity": float(cur["relative_humidity_2m"]),
            "wind_speed": float(cur["wind_speed_10m"]),
            "condition": condition,
            "icon": weather_icon(condition, observed.hour),
            "source": "Open-Meteo",
            "observed_at": observed.strftime("%Y-%m-%d %H:%M"),
            "trend": trend,
        }
    except (requests.RequestException, KeyError, ValueError, TypeError) as exc:
        add_log("WARN", "WeatherAgent", f"Open-Meteo 호출 실패: {exc.__class__.__name__}")
        return None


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
        "condition": "구름많음",
        "icon": "⛅",
        "source": "Sample",
        "observed_at": now.strftime("%Y-%m-%d %H:%M"),
        "trend": trend,
    }


def _merge_forecast_into_trend(trend: List[TrendPoint], forecast: List[ForecastPoint]) -> List[TrendPoint]:
    """차트의 향후 구간(후반 12시간)을 기상청 예보 기온으로 덮어쓴다."""
    by_time = {f.time: f.temperature for f in forecast}
    half = len(trend) // 2
    return [
        TrendPoint(time=p.time, temperature=by_time.get(p.time, p.temperature)) if i >= half else p
        for i, p in enumerate(trend)
    ]


def get_current_weather() -> WeatherResponse:
    """기상청 → Open-Meteo → 샘플 순으로 현재 기상 데이터를 가져온다."""
    kma = fetch_kma_current()
    meteo = fetch_open_meteo()

    if kma:
        data = kma
        base_trend = meteo["trend"] if meteo else sample_weather()["trend"]
        data["trend"] = _merge_forecast_into_trend(base_trend, kma["forecast"])
    elif meteo:
        data = meteo
    else:
        data = sample_weather()

    add_log(
        "SUCCESS" if data["source"] == "KMA" else "WARN",
        "WeatherAgent",
        f"[{data['source']}] {LOCATION_NAME} {data['temperature']:.1f}°C, {data['condition']} (관측 {data['observed_at']})",
    )
    return WeatherResponse(location=LOCATION_NAME, **data)
