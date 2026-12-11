@echo off
chcp 65001 > nul
REM myAISky 백엔드 서버 실행 (프로젝트 루트 기준)
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=py"
)

echo [myAISky] http://127.0.0.1:8000  (종료: Ctrl+C)
%PY% -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
