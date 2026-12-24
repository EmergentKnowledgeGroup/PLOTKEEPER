@echo off
setlocal
where py.exe >nul 2>&1
if errorlevel 1 goto python
py.exe -3 -I -B -S "%~dp0scripts\pair_demo.py"
goto done
:python
python.exe -I -B -S "%~dp0scripts\pair_demo.py"
:done
if errorlevel 1 (
  echo Plotkeeper could not start. Check Python 3.11+ and your project ID.
  pause
  exit /b 1
)
