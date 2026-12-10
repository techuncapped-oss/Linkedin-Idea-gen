@echo off
cd /d "%~dp0"
set URL=http://localhost:8765

if not exist ".venv\Scripts\python.exe" (
    echo First-time setup (1-2 minutes)...
    python -m venv .venv || (
        echo Setup failed. Please make sure Python 3 is installed and added to PATH.
        pause
        exit /b 1
    )
)
.venv\Scripts\pip install -q -r requirements-local.txt || (
    echo Installing the app's parts failed. Check the internet connection.
    pause
    exit /b 1
)
rem pictures are drawn with Google Chrome; without it, download a private copy of Chromium once
if not exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" if not exist "%LOCALAPPDATA%\ms-playwright" .venv\Scripts\python -m playwright install chromium

echo LinkedIn Idea Generator is running at %URL%
echo Keep this window open while you use it. Close it to stop.
start "" "%URL%"
.venv\Scripts\python -m linkedin_idea_generator.web
pause
