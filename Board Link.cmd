@echo off
setlocal
pushd "%~dp0" || exit /b 1
py.exe -3 -I -B -S -c "import sys, tkinter; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 goto python
py.exe -3 -I -B -S board_link\desktop.py
goto done
:python
python.exe -I -B -S board_link\desktop.py
:done
if errorlevel 1 (
  echo Board Link requires Python 3.11 or newer with Tk.
  pause
  exit /b 1
)
popd
