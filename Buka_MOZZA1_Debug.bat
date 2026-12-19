@echo off
cd /d "%~dp0"
echo ============================================
echo   mozza1 - Mode Debug (Tampilkan Error)
echo ============================================
echo.
if exist ".venv\Scripts\python.exe" (
  .venv\Scripts\python.exe main.py
) else (
  python main.py
)
echo.
echo Proses berhenti dengan kode %errorlevel%.
pause
