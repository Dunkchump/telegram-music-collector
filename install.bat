@echo off
cd /d "%~dp0"
py -3 -m venv .venv
if errorlevel 1 (
  echo.
  echo Python 3.10 or newer was not found. Install Python, then run install.bat again.
  pause
  exit /b 1
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 (
  echo.
  echo pip could not be updated.
  pause
  exit /b 1
)
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Project dependencies could not be installed.
  pause
  exit /b 1
)
if not exist .env copy .env.example .env
echo.
echo Installation complete. Run start.bat to launch Telegram Music Collector.
pause
