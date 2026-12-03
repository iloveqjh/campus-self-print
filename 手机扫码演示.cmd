@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 请先运行“首次安装.cmd”。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 scripts\check_delivery.py --launch --lan --open %*
set "DEMO_EXIT=%ERRORLEVEL%"
pause
exit /b %DEMO_EXIT%
