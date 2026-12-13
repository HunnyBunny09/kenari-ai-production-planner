@echo off
REM Starts the whole system in 3 windows: simulator (8090), planning service (8100), dashboard (8501).
REM Settings (optional, type them in the same terminal BEFORE running this file):
REM   set SCENARIO=C:\full\path\to\scenario.json     (default: scenarios\practice1.json)
REM   set MODE=auto  and  set DAY_SECONDS=120         (default: manual - a day advances when you submit)
REM   set ALLOW_RESET=0                              (test day: practice controls off; default 1 = practice)
cd /d "%~dp0"
if "%SCENARIO%"=="" set "SCENARIO=%~dp0scenarios\practice1.json"
if "%MODE%"=="" set "MODE=manual"
if "%DAY_SECONDS%"=="" set "DAY_SECONDS=1800"
if "%ALLOW_RESET%"=="" set "ALLOW_RESET=1"
echo Scenario: %SCENARIO%   Mode: %MODE%   Day seconds: %DAY_SECONDS%   Practice controls: %ALLOW_RESET%
start "Simulator 8090" cmd /k "cd /d "%~dp0app" && python server.py"
timeout /t 3 >nul
start "Planner service 8100" cmd /k "cd /d "%~dp0" && python -m uvicorn planner.service.app:app --port 8100"
timeout /t 6 >nul
start "Dashboard 8501" cmd /k "cd /d "%~dp0" && python -m streamlit run planner/dashboard/app.py"
echo.
echo Dashboard: http://localhost:8501  - keys are in .env (PLANNER_API_KEYS). Close the 3 windows to stop.
