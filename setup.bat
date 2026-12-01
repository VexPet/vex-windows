@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo  Vex setup
echo  ---------
echo  This installs packages, optionally downloads the offline voice model,
echo  creates a Startup shortcut, and can start Vex.
echo.

set "PY="
if exist "%LocalAppData%\Programs\Python\Python311\python.exe" set "PY=%LocalAppData%\Programs\Python\Python311\python.exe"
if not defined PY if exist "%ProgramFiles%\Python311\python.exe" set "PY=%ProgramFiles%\Python311\python.exe"
if not defined PY (
  py -3.11 -c "import sys; print(sys.executable)" > "%TEMP%\vex_py.txt" 2>nul
  if exist "%TEMP%\vex_py.txt" (
    set /p PY=<"%TEMP%\vex_py.txt"
  )
)
if not defined PY (
  where python >nul 2>&1 && for /f "delims=" %%I in ('where python') do (
    if not defined PY set "PY=%%I"
  )
)

if not defined PY (
  echo Python 3.11 was not found.
  echo Install it from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH", then run setup.bat again.
  pause
  exit /b 1
)

echo Using: %PY%
"%PY%" -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,11) else 1)" 2>nul
if errorlevel 1 (
  echo.
  echo Warning: this is not Python 3.11. Vex is tested on 3.11.
  echo Continuing anyway...
  echo.
)

echo.
echo Installing Python packages...
"%PY%" -m pip install --user -r "%~dp0requirements.txt"
if errorlevel 1 (
  echo pip install failed. Check your internet connection and try again.
  pause
  exit /b 1
)

echo.
choice /C YN /M "Download the optional offline voice model now (about 40 MB)"
if errorlevel 2 goto SKIPVOICE
echo Downloading Vosk small English model...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$dest = Join-Path $env:LOCALAPPDATA 'Vex\models'; New-Item -ItemType Directory -Force -Path $dest | Out-Null; $model = Join-Path $dest 'vosk-model-small-en-us-0.15'; if (Test-Path (Join-Path $model 'am')) { Write-Host 'Model already present.'; exit 0 }; $zip = Join-Path $dest 'vosk-model-small-en-us-0.15.zip'; Write-Host 'Fetching https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip'; Invoke-WebRequest -Uri 'https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip' -OutFile $zip; Expand-Archive -Force -Path $zip -DestinationPath $dest; Remove-Item $zip -Force; if (Test-Path (Join-Path $model 'am')) { Write-Host 'Voice model ready.' } else { Write-Host 'Download finished but the model folder looks incomplete.'; exit 1 }"
if errorlevel 1 (
  echo Voice model download failed. You can try again later, or skip voice.
  echo Vex will still run without it.
)
goto AFTERVOICE

:SKIPVOICE
echo Skipping the voice model. You can re-run setup.bat later to download it.

:AFTERVOICE
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
if not exist "%STARTUP_DIR%" mkdir "%STARTUP_DIR%"
set "STARTUP=%STARTUP_DIR%\VexPet.bat"
set "APPDIR=%~dp0"
if "%APPDIR:~-1%"=="\" set "APPDIR=%APPDIR:~0,-1%"

> "%STARTUP%" (
  echo @echo off
  echo if exist "%%LOCALAPPDATA%%\Vex\quit.flag" del "%%LOCALAPPDATA%%\Vex\quit.flag"
  echo start "" /min wscript //nologo "%APPDIR%\watchdog.vbs"
)
echo Startup shortcut written:
echo   %STARTUP%

echo.
choice /C YN /M "Start Vex now"
if errorlevel 2 goto DONE
if exist "%APPDIR%\watchdog.vbs" (
  start "" /min wscript //nologo "%APPDIR%\watchdog.vbs"
) else (
  call "%APPDIR%\launch.bat"
)
echo Vex should appear on the desktop in a few seconds.
echo.

:DONE
echo Setup finished. Read README.txt for rename, phone pairing, commands, and keys.
echo Data files will live in %%LOCALAPPDATA%%\Vex\
pause
exit /b 0
