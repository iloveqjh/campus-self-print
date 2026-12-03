@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 还未完成首次安装。请先双击“首次安装.cmd”，安装完成后再打开此文件。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "scripts\check_delivery.py" --launch --open %*
set "DEMO_EXIT=%ERRORLEVEL%"
pause
exit /b %DEMO_EXIT%
