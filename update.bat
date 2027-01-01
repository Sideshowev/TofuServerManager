@echo off
REM Tofu - update in one step: takes the newest TofuServerManager*.zip from this folder
REM or from Downloads, copies it in, builds the installer and installs it.
REM Your servers, settings and backups are never touched. Installing while Tofu runs is
REM fine: it moves to the new version by itself once nobody is playing.
REM You can also drop a zip onto this file. With no zip it builds what is in this folder.
REM The work is done by tools\update_from_zip.py.
title Update Tofu
if not defined PYTHON if exist "%~dp0find_python.bat" call "%~dp0find_python.bat"
if not defined PYTHON (where py >nul 2>&1 && set "PYTHON=py -3")
if not defined PYTHON set "PYTHON=python"
REM The next line must stay ONE line and the last one: an update replaces this file while it runs.
cd /d "%~dp0" & %PYTHON% "%~dp0tools\update_from_zip.py" %* & pause & exit /b
