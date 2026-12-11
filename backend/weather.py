"""기상 데이터 수집 — Korea Meteorological Administration (KMA) 전용.

- 기온·습도·풍속·강수형태·1시간 강수량: 초단기실황(getUltraSrtNcst)
- 하늘상태(맑음/구름많음/흐림)와 향후 6시간 예보: 초단기예보(getUltraSrtFcst)
  (초단기실황에는 하늘상태 항목이 없어서 함께 조회한다)
- 기온 추이 차트: 지난 6시간 초단기실황 관측값 + 향후 6시간 초단기예보
- 기상청 호출이 실패하면 마지막으로 성공한 기상청 데이터를 stale=True 로 돌려준다.
  (메모리에 없으면 SQLite weather_logs 의 가장 최근 기상청 기록으로 폴백, 그것도 없으면 None)
- 일시적 오류(타임아웃·연결 오류·HTTP 5xx)만 1회 재시도한다. 403·인증키 오류는 재시도하지 않는다.
"""

import re
import sqlite3
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import requests

from . import database
from .agent_logs import add_log
from .config import HTTP_TIMEOUT, KMA_NX, KMA_NY, KMA_SERVICE_KEY, KST, LOCATION_NAME
from .schemas import ForecastPoint, TrendPoint, WeatherResponse

KMA_SOURCE = "Korea Meteorological Administration (KMA)"
KMA_BASE_URL = "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/"
PAST_HOURS = 6  # 차트에 표시할 지난 관측 시간 수
RETRY_STATUS = {500, 502, 503, 504}  # 일시적 서버 오류만 재시도
RETRY_BACKOFF = 0.5  # seconds

# 인증키·권한 문제로 분류되는 응답 (코드로 치유 불가, 재시도 안 함)
AUTH_HTTP_STATUS = {401, 403}
AUTH_KMA_CODES = {"KEY", "XML", "20", "30", "31", "32", "33"}
_XML_CODE_RE = re.compile(r"<(?:returnReasonCode|resultCode)>\s*(\d+)\s*</")

PTY_LABELS = {  # 기상청 강수형태 코드
    "1": "비",
    "2": "비/눈",
    "3": "눈",
    "5": "빗방울",
    "6": "빗방울/눈날림",
    "7": "눈날림",
}
SKY_LABELS = {"1": "맑음", "3": "구름많음", "4": "흐림"}  # 기상청 하늘상태 코드

ICONS = {
    "맑음": "☀️", "구름많음": "⛅", "흐림": "☁️",
    "비": "🌧️", "비/눈": "🌨️", "눈": "❄️",
    "빗방울": "🌦️", "빗방울/눈날림": "🌨️", "눈날림": "🌨️",
}


class KmaError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code} {message}")
        self.code = code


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


def _err_text(exc: Exception) -> str:
    """로그용 오류 설명. 인증키가 담긴 요청 URL이 남지 않도록 str(exc)는 KmaError 에만 쓴다.

    requests 예외(HTTPError/ConnectionError 등)의 str()에는 serviceKey 가 포함된 URL이 들어가므로
    클래스명과 HTTP 상태 코드만 사용한다.
    """
    if isinstance(exc, KmaError):
        code = exc.code
        if code in AUTH_KMA_CODES:
            return f"{exc} · 인증키/권한 확인 필요(공공데이터포털)"
        if code == "22":
            return f"{exc} · 일일 호출 한도 초과"
        if code in ("10", "11"):
            return f"{exc} · 요청 파라미터 오류"
        return str(exc)
    if isinstance(exc, requests.HTTPError):
        status = getattr(exc.response, "status_code", None)
        if status in AUTH_HTTP_STATUS:
            return f"HTTP {status} · 인증키/권한 확인 필요(공공데이터포털)"
        if status is not None and status >= 500:
            return f"HTTP {status} · 기상청 서버 일시 오류"
        return f"HTTP {status}" if status is not None else "HTTPError"
    if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        return f"{exc.__class__.__name__} · 일시적 네트워크 오류"
    return exc.__class__.__name__


# ---------------------------------------------------------------------------
# 기상청 Open API 호출
# ---------------------------------------------------------------------------
def _http_get(url: str, params: dict) -> requests.Response:
    """일시적 오류(타임아웃·연결 오류·HTTP 5xx)만 1회 재시도. 4xx(403 등)는 즉시 예외."""
    for attempt in range(2):
        last = attempt == 1
        try:
            res = requests.get(url, params=params, timeout=HTTP_TIMEOUT)
        except (requests.Timeout, requests.ConnectionError):
            if last:
                raise
            time.sleep(RETRY_BACKOFF)
            continue
        if res.status_code in RETRY_STATUS and not last:
            time.sleep(RETRY_BACKOFF)
            continue
        res.raise_for_status()
        return res
    raise RuntimeError("unreachable")  # pragma: no cover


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
    res = _http_get(KMA_BASE_URL + operation, params)
    try:
        body = res.json()["response"]
    except ValueError:
        # 인증키 오류 등은 JSON 대신 XML로 응답한다 (returnReasonCode 30 = 키 미등록 등)
        match = _XML_CODE_RE.search(res.text or "")
        code = match.group(1) if match else "XML"
        raise KmaError(code, "XML 응답") from None
    header = body["header"]
    if header["resultCode"] != "00":
        raise KmaError(header["resultCode"], header["resultMsg"])
    return body["body"]["items"]["item"]


def _latest_base(now: datetime) -> datetime:
    """매시 정각 자료는 약 40분 뒤 공개되므로 45분 전이면 한 시간 전을 기준으로 한다."""
    base = now if now.minute >= 45 else now - timedelta(hours=1)
    return base.replace(minute=0, second=0, microsecond=0)


def fetch_ultra_ncst(base: datetime) -> Dict[str, str]:
    """초단기실황 한 시각(base 정각)의 관측값."""
    items = _kma_call("getUltraSrtNcst", base, base.strftime("%H00"), rows=10)
    values = {i["category"]: i["obsrValue"] for i in items}
    values["_base"] = items[0]["baseDate"] + items[0]["baseTime"]
    return values


def fetch_latest_ncst() -> Dict[str, str]:
    """가장 최근 초단기실황. 아직 공개 전(03 NO_DATA)이면 한 시간 전 자료."""
    base = _latest_base(datetime.now(KST))
    try:
        return fetch_ultra_ncst(base)
    except KmaError as exc:
        if exc.code != "03":
            raise
        return fetch_ultra_ncst(base - timedelta(hours=1))


def fetch_ultra_fcst() -> List[Dict[str, str]]:
    """초단기예보: 매시 30분 발표, 약 45분 이후 제공. 향후 6시간 시간별 예보."""
    base = _latest_base(datetime.now(KST))
    last_exc: Optional[KmaError] = None
    for b in (base, base - timedelta(hours=1)):
        try:
            items = _kma_call("getUltraSrtFcst", b, b.strftime("%H30"), rows=60)
            break
        except KmaError as exc:
            last_exc = exc
            if exc.code != "03":
                raise
    else:
        raise last_exc  # type: ignore[misc]

    slots: Dict[str, Dict[str, str]] = defaultdict(dict)
    for i in items:
        key = i["fcstDate"] + i["fcstTime"]
        slots[key][i["category"]] = i["fcstValue"]
        slots[key]["_at"] = key
    return [slots[k] for k in sorted(slots)]


# 지난 관측값은 바뀌지 않으므로 메모리에 보관해 API 호출을 줄인다.
_past_temp_cache: Dict[str, float] = {}
_cache_lock = threading.Lock()


def fetch_past_temperatures(latest: datetime, hours: int = PAST_HOURS) -> List[TrendPoint]:
    """latest 이전 hours 시간의 초단기실황 기온 (오래된 순)."""
    bases = [latest - timedelta(hours=h) for h in range(hours, 0, -1)]
    with _cache_lock:
        missing = [b for b in bases if b.strftime("%Y%m%d%H") not in _past_temp_cache]

    def load(b: datetime) -> Tuple[str, Optional[float]]:
        try:
            return b.strftime("%Y%m%d%H"), _to_float(fetch_ultra_ncst(b).get("T1H"))
        except (requests.RequestException, KmaError, KeyError, IndexError, TypeError):
            return b.strftime("%Y%m%d%H"), None

    if missing:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(load, missing))
        with _cache_lock:
            for key, temp in results:
                if temp is not None:
                    _past_temp_cache[key] = temp
            # 하루 지난 항목 정리
            cutoff = (latest - timedelta(hours=24)).strftime("%Y%m%d%H")
            for key in [k for k in _past_temp_cache if k < cutoff]:
                del _past_temp_cache[key]

    with _cache_lock:
        return [
            TrendPoint(time=b.strftime("%H:00"), temperature=_past_temp_cache[b.strftime("%Y%m%d%H")])
            for b in bases
            if b.strftime("%Y%m%d%H") in _past_temp_cache
        ]


# ---------------------------------------------------------------------------
# 현재 날씨 조합
# ---------------------------------------------------------------------------
_last_success: Optional[WeatherResponse] = None


def fetch_kma_weather() -> WeatherResponse:
    """기상청 초단기실황 + 초단기예보 + 지난 관측으로 현재 날씨를 만든다. 실패 시 예외."""
    if not KMA_SERVICE_KEY:
        raise KmaError("KEY", "KMA_SERVICE_KEY 미설정")

    ncst = fetch_latest_ncst()
    observed = datetime.strptime(ncst["_base"], "%Y%m%d%H%M").replace(tzinfo=KST)

    try:
        fcst = fetch_ultra_fcst()
    except (requests.RequestException, KmaError, KeyError, IndexError, TypeError) as exc:
        add_log("WARN", "WeatherAgent", f"[KMA] 초단기예보 실패, 하늘상태 생략: {_err_text(exc)}")
        fcst = []

    temperature = float(ncst["T1H"])
    sky_now = fcst[0].get("SKY") if fcst else None
    condition = kma_condition(ncst.get("PTY"), sky_now)

    forecast: List[ForecastPoint] = []
    for slot in fcst:
        at = datetime.strptime(slot["_at"], "%Y%m%d%H%M")
        temp = _to_float(slot.get("T1H"))
        if temp is None:
            continue
        cond = kma_condition(slot.get("PTY"), slot.get("SKY"))
        forecast.append(ForecastPoint(time=at.strftime("%H:%M"), temperature=temp, condition=cond, icon=weather_icon(cond, at.hour)))

    past = fetch_past_temperatures(observed)
    trend = past + [TrendPoint(time=observed.strftime("%H:00"), temperature=temperature)] + [
        TrendPoint(time=f.time, temperature=f.temperature) for f in forecast
    ]

    return WeatherResponse(
        location=LOCATION_NAME,
        grid=f"nx={KMA_NX}, ny={KMA_NY}",
        temperature=temperature,
        humidity=_to_float(ncst.get("REH")),
        wind_speed=_to_float(ncst.get("WSD")),
        rain_1h=_to_float(ncst.get("RN1"), 0.0),
        condition=condition,
        icon=weather_icon(condition, observed.hour),
        source=KMA_SOURCE,
        observed_at=observed.strftime("%Y-%m-%d %H:%M"),
        trend=trend,
        trend_now_index=len(past),
        forecast=forecast,
    )


def _db_fallback() -> Optional[WeatherResponse]:
    """SQLite weather_logs 의 가장 최근 기상청 기록으로 지연(stale) 응답을 만든다. 없으면 None.

    서버 재시작 직후처럼 메모리 캐시가 비어 있을 때만 쓰인다. 읽기 전용이며 적재하지 않는다.
    """
    try:
        records = database.list_weather(1)
    except sqlite3.Error as exc:
        add_log("ERROR", "DBAgent", f"캐시 조회 실패: {exc.__class__.__name__}")
        return None
    if not records:
        return None
    rec = records[0]
    try:
        observed = datetime.strptime(rec.timestamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return WeatherResponse(
        location=LOCATION_NAME,
        grid=f"nx={KMA_NX}, ny={KMA_NY}",
        temperature=rec.temperature,
        condition=rec.condition,
        icon=weather_icon(rec.condition, observed.hour),
        source=KMA_SOURCE,
        observed_at=observed.strftime("%Y-%m-%d %H:%M"),
        stale=True,
        trend=[TrendPoint(time=observed.strftime("%H:00"), temperature=rec.temperature)],
        trend_now_index=0,
        forecast=[],
    )


def _fallback() -> Optional[WeatherResponse]:
    """기상청 실패 시: 메모리의 마지막 성공 데이터 → DB 마지막 기록 → None 순으로 폴백."""
    if _last_success is not None:
        add_log("WARN", "WeatherAgent", f"마지막 기상청 데이터(관측 {_last_success.observed_at})를 표시합니다")
        return _last_success.model_copy(update={"stale": True, "saved_record": None})
    cached = _db_fallback()
    if cached is not None:
        add_log("WARN", "WeatherAgent", f"DB에 저장된 마지막 기상청 기록(관측 {cached.observed_at})을 표시합니다")
    return cached


def get_current_weather() -> Optional[WeatherResponse]:
    """기상청 현재 날씨. 실패하면 마지막 성공 데이터(메모리 → DB)를 stale=True 로, 그것도 없으면 None."""
    global _last_success
    try:
        weather = fetch_kma_weather()
    except (requests.RequestException, KmaError, KeyError, IndexError, TypeError, ValueError) as exc:
        add_log("ERROR", "WeatherAgent", f"[{KMA_SOURCE}] 초단기실황 조회 실패: {_err_text(exc)}")
        return _fallback()
    except Exception as exc:  # 예상 못한 응답 구조 변화 등이 500으로 새지 않도록 (클래스명만 기록)
        add_log("ERROR", "WeatherAgent", f"[{KMA_SOURCE}] 예상치 못한 오류: {_err_text(exc)}")
        return _fallback()

    _last_success = weather
    add_log(
        "SUCCESS",
        "WeatherAgent",
        f"[{KMA_SOURCE}] {LOCATION_NAME} {weather.temperature:.1f}°C, {weather.condition} (관측 {weather.observed_at})",
    )
    return weather
