@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 当前目录还没有安装校园打印。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 scripts\stop_demo.py
set "STOP_EXIT=%ERRORLEVEL%"
pause
exit /b %STOP_EXIT%
