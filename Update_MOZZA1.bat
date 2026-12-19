@echo off
cd /d "%~dp0"
echo ============================================
echo   mozza1 - Update Otomatis dari GitHub
echo ============================================
echo.
echo [1/3] Menutup proses mozza1 lama...
taskkill /F /IM pythonw.exe >nul 2>&1

echo [2/3] Mengambil file terbaru dari GitHub (ZIP Sync)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; $zip=Join-Path $env:TEMP 'mozza1-main.zip'; $ext=Join-Path $env:TEMP 'mozza1-main-ext'; if(Test-Path $ext){Remove-Item $ext -Recurse -Force}; Invoke-WebRequest 'https://github.com/jarvismozza-ux/mozza1/archive/refs/heads/main.zip' -OutFile $zip; Expand-Archive -Path $zip -DestinationPath $ext -Force; $src=Join-Path $ext 'mozza1-main'; $dst=(Get-Location).Path; foreach($d in @('config','core','ui','voice','tools','scripts','tests')){ $sd=Join-Path $src $d; if(Test-Path $sd){ Get-ChildItem -Path $sd -Recurse -File | ForEach-Object { $rel=$_.FullName.Substring($src.Length + 1); $out=Join-Path $dst $rel; New-Item -ItemType Directory -Force -Path (Split-Path $out -Parent) | Out-Null; Copy-Item $_.FullName -Destination $out -Force } } }; foreach($f in @('main.py','requirements.txt','.env.example','README.md','Buka_MOZZA1.vbs','Buka_MOZZA1_Debug.bat','Setup_Pertama_Kali.bat','Update_MOZZA1.bat')){ $sf=Join-Path $src $f; if(Test-Path $sf){ Copy-Item $sf -Destination (Join-Path $dst $f) -Force } }; Remove-Item $zip,$ext -Recurse -Force -ErrorAction SilentlyContinue"

echo [3/3] Memeriksa library & menyalakan mozza1...
powershell -NoProfile -Command "$h=(Get-FileHash 'requirements.txt').Hash; $hf='.venv\.req_hash'; if((Test-Path '.venv\Scripts\pip.exe') -and (-not (Test-Path $hf) -or (Get-Content $hf -Raw).Trim() -ne $h)){ & '.venv\Scripts\pip.exe' install --quiet -r requirements.txt; if($LASTEXITCODE -eq 0){ Set-Content -Path $hf -Value $h } }"
echo.
echo SELESAI! Menyalakan mozza1...
wscript "%~dp0Buka_MOZZA1.vbs"
