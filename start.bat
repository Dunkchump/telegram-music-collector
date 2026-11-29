@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run install.bat first.
  pause
  exit /b 1
)
call .venv\Scripts\activate.bat
echo.
echo Starting Telegram Music Collector at http://localhost:8501
echo Keep this window open while using the app. Press Ctrl+C to stop it.
echo.
python -m streamlit run app.py
if errorlevel 1 (
  echo.
  echo The application could not start. Check the error above.
  pause
)
