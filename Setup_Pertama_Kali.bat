@echo off
cd /d "%~dp0"
echo ============================================
echo   mozza1 - Setup Otomatis Pertama Kali
echo ============================================
echo.
echo [1/4] Menyiapkan Python virtual environment (.venv)...
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Python 3.11+ tidak ditemukan. Install Python dari python.org lalu coba lagi.
  pause
  exit /b 1
)

echo [2/4] Menginstall library mozza1 (PyQt6, google-genai, suara)...
call .venv\Scripts\python.exe -m pip install --upgrade pip
call .venv\Scripts\pip.exe install -r requirements.txt
if %errorlevel% neq 0 (
  echo [ERROR] Gagal install library. Cek koneksi internet kamu.
  pause
  exit /b 1
)

echo [3/4] Memeriksa file .env (GEMINI_API_KEY)...
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo File .env baru dibuat dari .env.example.
  echo Silakan isi GEMINI_API_KEY di Notepad yang terbuka lalu simpan (Ctrl+S).
  notepad ".env"
)

echo [4/4] Membuat shortcut "mozza1" di Desktop...
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(\"$([Environment]::GetFolderPath('Desktop'))\mozza1.lnk\"); $s.TargetPath='%~dp0Buka_MOZZA1.vbs'; $s.WorkingDirectory='%~dp0'; $s.Save()"

echo.
echo SELESAI! Shortcut "mozza1" sudah ada di Desktop kamu.
echo Menyalakan mozza1 sekarang...
wscript "%~dp0Buka_MOZZA1.vbs"
