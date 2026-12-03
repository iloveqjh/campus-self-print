@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 请先运行“首次安装.cmd”。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 scripts\check_delivery.py --launch --school-trial --open %*
set "TRIAL_EXIT=%ERRORLEVEL%"
pause
exit /b %TRIAL_EXIT%
