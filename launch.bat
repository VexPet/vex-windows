@echo off
setlocal
cd /d "%~dp0"
set "PYW=%LocalAppData%\Programs\Python\Python311\pythonw.exe"
set "PY=%LocalAppData%\Programs\Python\Python311\python.exe"
if exist "%PYW%" (
  start "" "%PYW%" "%~dp0pet.py"
  exit /b 0
)
where pythonw >nul 2>&1 && (
  start "" pythonw "%~dp0pet.py"
  exit /b 0
)
if exist "%PY%" (
  start "" "%PY%" "%~dp0pet.py"
  exit /b 0
)
where python >nul 2>&1 && (
  start "" python "%~dp0pet.py"
  exit /b 0
)
echo Python was not found. Vex needs the Python already on this PC.
pause
exit /b 1
