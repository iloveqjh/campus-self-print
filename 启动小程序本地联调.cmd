@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 请先运行“首次安装.cmd”，再打开小程序本地联调。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "scripts\start.py" --mini-demo %*
set "MINI_PRINT_EXIT=%ERRORLEVEL%"
if not "%MINI_PRINT_EXIT%"=="0" pause
exit /b %MINI_PRINT_EXIT%
