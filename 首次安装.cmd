@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info.__lt__((3,12)))" >nul 2>nul
    if not errorlevel 1 goto use_existing
)
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(sys.version_info.__lt__((3,12)))" >nul 2>nul
    if not errorlevel 1 goto use_launcher
)
where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys; sys.exit(sys.version_info.__lt__((3,12)))" >nul 2>nul
    if not errorlevel 1 goto use_python
)
echo 本机需要 Python 3.12 或更新版本。请从以下官方地址安装：
echo https://www.python.org/downloads/windows/
echo 安装时选择 Add python.exe to PATH，再双击此文件。
pause
exit /b 1

:use_existing
".venv\Scripts\python.exe" "scripts\setup_demo.py" %*
goto finished
:use_launcher
py -3 "scripts\setup_demo.py" %*
goto finished
:use_python
python "scripts\setup_demo.py" %*
:finished
set "DEMO_EXIT=%ERRORLEVEL%"
pause
exit /b %DEMO_EXIT%
