@echo off
REM Full OpenAI evaluation on your own PC (about 12 minutes). Results go to eval\results and docs\.
cd /d "%~dp0"
echo === 0/6 Checking OpenAI connection ===
python -c "from planner.ai.llm import LLM; l=LLM(); r=l.client().chat.completions.create(model=l.model, messages=[{'role':'user','content':'Reply OK'}]); print('OpenAI OK:', l.model, r.choices[0].message.content)" || (echo OpenAI call failed - see the error above & pause & exit /b 1)
echo === 1/6 Parser accuracy (103 scenario messages + 8 injection tests) ===
python -m planner.ai.eval_parser --mode llm
echo === 2/6 HOLDOUT: 16 fresh messages + 2 follow-up sequences ===
python -m planner.ai.eval_holdout --mode llm
python -m planner.ai.eval_holdout --mode rules
echo === 3/6 All 5 scenarios with the LLM parser + explainer ===
python -m planner.evaluate --policies engine-llm
echo === 4/6 Cost estimate from real token counts ===
python -m planner.cost_estimate
echo === 5/6 Writing docs\EVALUATION.md and docs\COST.md ===
python -m planner.report
echo.
echo DONE. Tell Claude "done".
pause
