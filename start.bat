@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "VENV=.venv\Scripts\python.exe"
if exist "%VENV%" (
  "%VENV%" -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
  if not errorlevel 1 goto dependencies
)
for %%P in ("py -3" "python3.12" "python" "python3") do (
  %%~P -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
  if not errorlevel 1 (
    %%~P -m venv .venv
    if not errorlevel 1 goto dependencies
  )
)
echo Установите Python 3.11 или новее с поддержкой venv и добавьте его в PATH.
goto failed

:dependencies
"%VENV%" -m pip install --disable-pip-version-check --quiet -r requirements.txt
if errorlevel 1 goto failed
if not exist ".env" copy /y ".env.example" ".env" >nul
"%VENV%" -B bot.py
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
