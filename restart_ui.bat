@echo off
REM Restart ONLY the planning service and the dashboard (the simulator keeps its current day).
REM First close the "Planner service 8100" and "Dashboard 8501" windows.
cd /d "%~dp0"
start "Planner service 8100" cmd /k "cd /d "%~dp0" && python -m uvicorn planner.service.app:app --port 8100"
timeout /t 6 >nul
start "Dashboard 8501" cmd /k "cd /d "%~dp0" && python -m streamlit run planner/dashboard/app.py"
