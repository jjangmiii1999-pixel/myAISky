"""기상청(KMA) 장애 상황 자가 치유 검증.

requests.get 을 monkeypatch 해서 403 / 타임아웃 / 연결 오류 / XML 응답 / 파싱 오류 / 5xx / 03 NO_DATA 를
시뮬레이션하고, /api/weather 가 500 없이 정상·stale 폴백·503 으로 응답하는지 확인한다.

- 운영 DB(backend/weather_logs.db)는 건드리지 않는다: MYAISKY_DB_PATH 를 임시 파일로 지정.
- 자동 수집은 끈다: MYAISKY_COLLECT_INTERVAL=0.
- 실제 인증키 대신 테스트 전용 가짜 키를 쓰며, 그 키나 요청 URL 이 로그/응답에 새지 않는지 검사한다.

실행 (프로젝트 루트):
    .venv\\Scripts\\python.exe tests\\test_weather_healing.py
    (pytest 가 있으면 pytest tests/test_weather_healing.py 도 가능)
"""

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

# --- backend import 전에 환경 구성 ------------------------------------------------
PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

FAKE_KEY = "TEST-ONLY-FAKE-SERVICE-KEY-7f3a9c"
_TMP_DIR = tempfile.mkdtemp(prefix="myaisky_test_")
os.environ["MYAISKY_DB_PATH"] = str(Path(_TMP_DIR) / "test_weather_logs.db")
os.environ["MYAISKY_COLLECT_INTERVAL"] = "0"
os.environ["KMA_SERVICE_KEY"] = FAKE_KEY  # config 는 setdefault 로 .env 를 읽으므로 실제 키를 덮어쓴다

import requests  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import config, database, weather  # noqa: E402
from backend.agent_logs import AGENT_LOGS  # noqa: E402
from backend.main import app, collect_and_store  # noqa: E402

assert config.DB_PATH.resolve() != (PROJECT_DIR / "backend" / "weather_logs.db").resolve(), "운영 DB 사용 금지"
assert config.KMA_SERVICE_KEY == FAKE_KEY, "테스트는 가짜 키로만 실행"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

# --- 가짜 기상청 ----------------------------------------------------------------------
CALLS = []
_handler = None
_real_get = requests.get


def _response(url, params, status=200, body=b"", ctype="application/json;charset=UTF-8"):
    prepared = requests.Request("GET", url, params=params).prepare()
    res = requests.Response()
    res.status_code = status
    res._content = body
    res.url = prepared.url  # 실제처럼 serviceKey 가 담긴 URL (HTTPError 메시지에 포함됨)
    res.reason = {200: "OK", 403: "Forbidden", 503: "Service Unavailable"}.get(status, "")
    res.headers["Content-Type"] = ctype
    res.encoding = "utf-8"
    res.request = prepared
    return res


def _full_url(url, params):
    return requests.Request("GET", url, params=params).prepare().url


def fake_get(url, params=None, timeout=None, **_):
    CALLS.append((url.rsplit("/", 1)[-1], dict(params or {})))
    return _handler(url, params or {})


def kma_ok(url, params, t1h="7.5"):
    op = url.rsplit("/", 1)[-1]
    bd, bt = params["base_date"], params["base_time"]
    if op == "getUltraSrtNcst":
        values = [("T1H", t1h), ("REH", "60"), ("WSD", "2.1"), ("RN1", "강수없음"), ("PTY", "0")]
        items = [
            {"baseDate": bd, "baseTime": bt, "category": c, "nx": 55, "ny": 127, "obsrValue": v}
            for c, v in values
        ]
    else:
        base = datetime.strptime(bd + bt, "%Y%m%d%H%M")
        items = []
        for h in range(1, 7):
            at = base + timedelta(hours=h)
            for c, v in (("T1H", "8"), ("SKY", "1"), ("PTY", "0")):
                items.append({
                    "baseDate": bd, "baseTime": bt, "category": c,
                    "fcstDate": at.strftime("%Y%m%d"), "fcstTime": at.strftime("%H00"),
                    "fcstValue": v, "nx": 55, "ny": 127,
                })
    body = {"response": {
        "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
        "body": {"dataType": "JSON", "items": {"item": items}, "pageNo": 1,
                 "numOfRows": len(items), "totalCount": len(items)},
    }}
    return _response(url, params, body=json.dumps(body).encode())


def kma_403(url, params):
    return _response(url, params, status=403, body=b"Forbidden", ctype="text/plain")


def kma_timeout(url, params):
    raise requests.exceptions.ReadTimeout(f"Read timed out. (url: {_full_url(url, params)})")


def kma_conn_error(url, params):
    raise requests.exceptions.ConnectionError(f"Max retries exceeded with url: {_full_url(url, params)}")


def kma_xml(url, params):
    xml = (
        "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
        "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>"
        "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
    )
    return _response(url, params, body=xml.encode(), ctype="text/xml;charset=UTF-8")


def kma_parse_error(url, params):
    return kma_ok(url, params, t1h="-")  # float("-") → ValueError


def kma_missing_items(url, params):
    body = {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"}, "body": {"items": ""}}}
    return _response(url, params, body=json.dumps(body).encode())


def kma_unexpected(url, params):
    raise RuntimeError(f"unexpected failure for {_full_url(url, params)}")


def make_5xx_then_ok():
    state = {"failed": False}

    def handler(url, params):
        if not state["failed"]:
            state["failed"] = True
            return _response(url, params, status=503, body=b"Service Unavailable", ctype="text/plain")
        return kma_ok(url, params)

    return handler


def kma_no_data_latest(url, params):
    """가장 최근 발표 시각은 아직 미공개(03 NO_DATA)인 상황."""
    latest = weather._latest_base(datetime.now(config.KST))
    op = url.rsplit("/", 1)[-1]
    latest_bt = latest.strftime("%H00" if op == "getUltraSrtNcst" else "%H30")
    if params["base_date"] == latest.strftime("%Y%m%d") and params["base_time"] == latest_bt:
        body = {"response": {"header": {"resultCode": "03", "resultMsg": "NO_DATA"}}}
        return _response(url, params, body=json.dumps(body).encode())
    return kma_ok(url, params)


# --- 헬퍼 ---------------------------------------------------------------------------
def reset(handler, keep_memory=True):
    """handler 설치. keep_memory=False 면 서버 재시작 직후처럼 메모리 캐시를 비운다."""
    global _handler
    _handler = handler
    CALLS.clear()
    AGENT_LOGS.clear()
    if not keep_memory:
        weather._last_success = None
        weather._past_temp_cache.clear()


def assert_no_leak(resp=None):
    texts = [f"{e.level} {e.agent} {e.message}" for e in AGENT_LOGS]
    if resp is not None:
        texts.append(resp.text)
    for t in texts:
        for secret in (FAKE_KEY, "serviceKey", "apis.data.go.kr"):
            assert secret not in t, f"민감정보 노출: {secret!r} in {t[:120]!r}"


def log_text():
    return "\n".join(f"{e.level} {e.agent} {e.message}" for e in AGENT_LOGS)


# --- 시나리오 -------------------------------------------------------------------------
def run_scenarios(client):
    results = []

    def check(name, fn):
        try:
            fn()
            results.append((name, True, ""))
        except AssertionError as exc:
            results.append((name, False, str(exc)))
        except Exception as exc:  # 예기치 못한 실패도 FAIL 로
            results.append((name, False, f"{exc.__class__.__name__}"))

    # (b) 재시작 직후 + 캐시 없음 + 403 → 503, 재시도 없음, (c) 키/URL 미노출
    def s_403_no_cache():
        reset(kma_403, keep_memory=False)
        r = client.get("/api/weather")
        assert r.status_code == 503, r.status_code
        assert len(CALLS) == 1, f"403 은 재시도 금지인데 호출 {len(CALLS)}회"
        logs = log_text()
        assert "HTTP 403" in logs and "인증키/권한 확인 필요" in logs, logs
        assert_no_leak(r)
        assert database.count_weather() == 0

    # (d) 캐시 없음 + 각종 오류 → 500 이 아닌 503
    def s_errors_no_cache():
        for h in (kma_timeout, kma_conn_error, kma_xml, kma_parse_error, kma_missing_items, kma_unexpected):
            reset(h, keep_memory=False)
            r = client.get("/api/weather")
            assert r.status_code == 503, f"{h.__name__}: {r.status_code}"
            assert_no_leak(r)
        assert database.count_weather() == 0

    def s_timeout_retry_once():
        reset(kma_timeout, keep_memory=False)
        client.get("/api/weather")
        assert len(CALLS) == 2, f"타임아웃은 1회 재시도: 호출 {len(CALLS)}회"
        assert "일시적 네트워크 오류" in log_text()

    def s_xml_code():
        reset(kma_xml, keep_memory=False)
        client.get("/api/weather")
        logs = log_text()
        assert "30 XML" in logs and "인증키/권한 확인 필요" in logs, logs
        assert len(CALLS) == 1

    # (a) 정상 → 200, stale=false, 임시 DB 적재 (RN1 "강수없음" 방어 포함)
    state = {}

    def s_normal():
        reset(kma_ok, keep_memory=False)
        r = client.get("/api/weather")
        assert r.status_code == 200, r.status_code
        data = r.json()
        assert data["stale"] is False
        assert data["source"] == "Korea Meteorological Administration (KMA)"
        assert data["temperature"] == 7.5 and data["rain_1h"] == 0.0
        assert data["saved_record"] and data["saved_record"]["id"] >= 1
        assert len(data["forecast"]) == 6
        assert database.count_weather() == 1
        state["observed_at"] = data["observed_at"]
        r2 = client.get("/api/weather")  # 같은 관측 시각은 중복 적재 안 함
        assert r2.status_code == 200 and database.count_weather() == 1
        assert_no_leak(r)

    # 메모리 캐시 있음 + 403 → 200 stale, (e) 적재 안 함
    def s_403_memory_cache():
        reset(kma_403, keep_memory=True)
        r = client.get("/api/weather")
        assert r.status_code == 200, r.status_code
        data = r.json()
        assert data["stale"] is True and data["saved_record"] is None
        assert data["observed_at"] == state["observed_at"]
        assert len(data["forecast"]) == 6  # 메모리 캐시는 전체 데이터 유지
        assert database.count_weather() == 1
        assert_no_leak(r)

    # (b) 재시작 직후(메모리 없음) + 403 + DB 캐시 있음 → 200 stale, (e) 적재 안 함
    def s_403_db_cache():
        reset(kma_403, keep_memory=False)
        r = client.get("/api/weather")
        assert r.status_code == 200, r.status_code
        data = r.json()
        assert data["stale"] is True and data["saved_record"] is None
        assert data["observed_at"] == state["observed_at"]
        assert data["temperature"] == 7.5
        assert data["source"] == "Korea Meteorological Administration (KMA)"
        assert "DB에 저장된 마지막 기상청 기록" in log_text()
        assert database.count_weather() == 1
        assert_no_leak(r)

        rep = client.post("/api/report")
        assert rep.status_code == 200 and "지연 데이터" in rep.json()["summary"], rep.status_code
        save = client.post("/api/weather/records")
        assert save.status_code == 503, save.status_code  # stale 은 적재하지 않음
        assert database.count_weather() == 1

    # (d) 재시작 직후 + 각종 오류 + DB 캐시 → 200 stale
    def s_errors_db_cache():
        for h in (kma_timeout, kma_conn_error, kma_xml, kma_parse_error, kma_missing_items, kma_unexpected):
            reset(h, keep_memory=False)
            r = client.get("/api/weather")
            assert r.status_code == 200, f"{h.__name__}: {r.status_code}"
            assert r.json()["stale"] is True, h.__name__
            assert_no_leak(r)
        assert database.count_weather() == 1

    def s_collect_no_raise():
        reset(kma_unexpected, keep_memory=False)
        w, created = collect_and_store()
        assert w is not None and w.stale and created is False

    def s_5xx_retry_recovers():
        reset(make_5xx_then_ok(), keep_memory=False)
        r = client.get("/api/weather")
        assert r.status_code == 200 and r.json()["stale"] is False, r.status_code
        assert database.count_weather() == 1

    def s_no_data_falls_back_hour():
        reset(kma_no_data_latest, keep_memory=False)
        r = client.get("/api/weather")
        assert r.status_code == 200 and r.json()["stale"] is False, r.status_code
        assert len(r.json()["forecast"]) == 6

    for name, fn in [
        ("b/c 403 + no cache -> 503, no retry, no key leak", s_403_no_cache),
        ("d timeout/conn/XML/parse/unexpected + no cache -> 503 (not 500)", s_errors_no_cache),
        ("timeout retried exactly once", s_timeout_retry_once),
        ("XML returnReasonCode 30 classified as key problem", s_xml_code),
        ("a normal KMA -> 200 stale=false, stored once", s_normal),
        ("403 + memory cache -> 200 stale, not stored", s_403_memory_cache),
        ("b/e restart + 403 + DB cache -> 200 stale, not stored", s_403_db_cache),
        ("d restart + errors + DB cache -> 200 stale", s_errors_db_cache),
        ("collect_and_store never raises on unexpected error", s_collect_no_raise),
        ("HTTP 503 once -> retry -> 200 fresh", s_5xx_retry_recovers),
        ("03 NO_DATA -> previous hour -> 200 fresh", s_no_data_falls_back_hour),
    ]:
        check(name, fn)
    return results


def test_weather_healing():
    weather.RETRY_BACKOFF = 0
    requests.get = fake_get
    try:
        with TestClient(app) as client:
            results = run_scenarios(client)
    finally:
        requests.get = _real_get
    failed = [r for r in results if not r[1]]
    for name, ok, msg in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -> {msg}" if msg else ""))
    assert not failed, f"{len(failed)} scenario(s) failed"


if __name__ == "__main__":
    code = 0
    try:
        test_weather_healing()
        print("ALL PASSED")
    except AssertionError as exc:
        print(f"FAILED: {exc}")
        code = 1
    finally:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)
    sys.exit(code)
