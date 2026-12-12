@echo off
REM One-click demo for Windows: drops the 5 sample messages into inbox\ and
REM lets the watcher process them, then opens the HTML report.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python is not installed. Get it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^) & pause & exit /b 1)

REM Default provider: GitHub Models (free). Override in .env if you prefer Groq.
if not defined LLM_BASE_URL set LLM_BASE_URL=https://models.github.ai/inference
if not defined LLM_MODEL set LLM_MODEL=openai/gpt-4.1
if exist .env goto run
if defined LLM_API_KEY goto run
set /p LLM_API_KEY=Paste your API key (github_pat_... or gsk_...) and press Enter:
(echo LLM_API_KEY=%LLM_API_KEY%& echo LLM_BASE_URL=%LLM_BASE_URL%& echo LLM_MODEL=%LLM_MODEL%)> .env
echo Saved to .env (this file is git-ignored and never uploaded).

:run
echo.
echo === Checking connection to the AI model ===
python triage.py check || (echo. & echo Connection test FAILED - send a screenshot of this window. & pause & exit /b 1)
echo.
if exist output\records.json del /q output\records.json
echo === Step 1: 5 new customer messages arrive in inbox\ ===
python triage.py seed --delay 0
echo.
echo === Steps 2-6: watcher picks them up: classify, enrich, route, escalate, save ===
python triage.py watch --once
echo.
echo === Done. Results are in the output\ folder. Opening the report... ===
start "" "output\report.html"
pause
