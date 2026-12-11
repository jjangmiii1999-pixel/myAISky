@echo off
chcp 65001 > nul
setlocal
REM myAISky backend launcher (double-click to run)
cd /d "%~dp0"

REM 1) Create virtual environment on first run
if not exist ".venv\Scripts\python.exe" (
    echo [myAISky] 가상환경 .venv 를 만드는 중...
    py -m venv .venv || python -m venv .venv
    if not exist ".venv\Scripts\python.exe" (
        echo [myAISky] Python을 찾을 수 없습니다. https://www.python.org 에서 설치 후 다시 실행하세요.
        pause
        exit /b 1
    )
)

REM 2) Install packages if missing
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, requests, pydantic" 2> nul
if errorlevel 1 (
    echo [myAISky] requirements.txt 패키지 설치 중...
    ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
    if errorlevel 1 (
        echo [myAISky] 패키지 설치에 실패했습니다.
        pause
        exit /b 1
    )
)

REM 3) Open the dashboard in the browser after a short delay
start "" /b cmd /c "timeout /t 3 > nul && start http://127.0.0.1:8000/"

REM 4) Start the server
echo [myAISky] 대시보드 : http://127.0.0.1:8000/
echo [myAISky] API 문서 : http://127.0.0.1:8000/docs
echo [myAISky] 종료하려면 Ctrl+C 를 누르세요.
".venv\Scripts\python.exe" -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

pause
