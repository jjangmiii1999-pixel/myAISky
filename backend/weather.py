"""기상 데이터 수집: 기상청 → Open-Meteo → 샘플 순으로 대체."""

from datetime import datetime, timedelta
from typing import Optional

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
from .schemas import TrendPoint, WeatherResponse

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
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림",
    45: "안개", 48: "안개",
    51: "이슬비", 53: "이슬비", 55: "이슬비",
    61: "비", 63: "비", 65: "강한 비",
    71: "눈", 73: "눈", 75: "강한 눈",
    80: "소나기", 81: "소나기", 82: "강한 소나기",
    95: "뇌우", 96: "뇌우/우박", 99: "뇌우/우박",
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
        return {
            "temperature": float(values["T1H"]),
            "humidity": float(values.get("REH", 0)),
            "wind_speed": float(values.get("WSD", 0)),
            "condition": PTY_LABELS.get(str(values.get("PTY", "0")), "알 수 없음"),
            "source": "KMA",
            "observed_at": base.strftime("%Y-%m-%d %H:00"),
        }
    except (requests.RequestException, KeyError, ValueError, TypeError) as exc:
        add_log("WARN", "WeatherAgent", f"기상청 API 호출 실패: {exc.__class__.__name__}")
        return None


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
        return {
            "temperature": float(cur["temperature_2m"]),
            "humidity": float(cur["relative_humidity_2m"]),
            "wind_speed": float(cur["wind_speed_10m"]),
            "condition": WMO_LABELS.get(int(cur["weather_code"]), "알 수 없음"),
            "source": "Open-Meteo",
            "observed_at": cur["time"].replace("T", " "),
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
