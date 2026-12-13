@echo off
REM Tests which OpenAI models your key/project may use and sets the best one in .env (one tiny call per model).
cd /d "%~dp0"
python -m planner.ai.check_models
pause
