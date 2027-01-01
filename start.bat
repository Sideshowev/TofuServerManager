@echo off
REM Tofu Server Manager - opens the app without a console window.
REM Use start_debug.bat to see log output in a console.
REM The first time it also installs the Python packages Tofu needs.

if defined PYTHONW goto run

if defined PYTHON set "PYTHONW=%PYTHON%"
if defined PYTHON goto check

if exist "%~dp0find_python.bat" call "%~dp0find_python.bat"

if not defined PYTHON where py >nul 2>&1 && set "PYTHON=py -3"
if not defined PYTHON where python >nul 2>&1 && set "PYTHON=python"
if not defined PYTHON goto nopython

set "PYTHONW=pythonw"
if "%PYTHON:~0,3%"=="py " set "PYTHONW=pyw %PYTHON:~3%"

:check
%PYTHON% -c "import customtkinter, psutil" >nul 2>&1 && goto run

echo Tofu needs a few Python packages. Installing them now - this can take a few minutes...
%PYTHON% -m pip install -q -r "%~dp0requirements.txt" && goto run
%PYTHON% -m pip install -q --user -r "%~dp0requirements.txt" && goto run
echo.
echo The packages couldn't be installed, so Tofu can't open. The lines above say why.
echo Check this PC's internet connection, then run start.bat again.
pause
exit /b 1

:nopython
echo Tofu needs Python, and this PC doesn't have it. Get it from https://www.python.org/downloads/
echo then run start.bat again.
pause
exit /b 1

:run
start "" %PYTHONW% "%~dp0app.py"
exit /b 0
