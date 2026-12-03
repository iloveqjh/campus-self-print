@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -X utf8 scripts\diagnose.py
) else (
  echo 请先运行“首次安装.cmd”。
)
pause
