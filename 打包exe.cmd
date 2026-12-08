@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "%~dp0build_exe.py"
) else (
  py -3 "%~dp0build_exe.py"
)
if errorlevel 1 pause
