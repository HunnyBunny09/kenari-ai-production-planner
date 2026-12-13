@echo off
REM Re-run the 5 scenarios with the final parser (messages are cached; ~5 minutes), then rebuild the reports.
cd /d "%~dp0"
python -m planner.evaluate --policies engine-llm
python -m planner.cost_estimate
python -m planner.report
echo.
echo DONE. Tell Claude "done".
pause
