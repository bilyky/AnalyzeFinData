@echo off
rem Morning pull from PROD (needs the prod6 SSH route). Extra arguments pass through, e.g. --dry-run.
setlocal
cd /d "%~dp0..\.."
set PYTHONIOENCODING=utf-8
if not exist "venv_new\Scripts\python.exe" (
  echo venv_new\Scripts\python.exe not found in %CD%
  if "%~1"=="" pause
  exit /b 2
)
"venv_new\Scripts\python.exe" scripts\sync\prod_morning_pull.py %*
set RC=%ERRORLEVEL%
if not "%RC%"=="0" echo PROD pull FAILED (exit %RC%)
if "%~1"=="" pause
exit /b %RC%
