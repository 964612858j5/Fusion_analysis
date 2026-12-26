@echo off
rem Process a folder of slides with one settings file, without a window (batch.py):
rem   block01-batch.cmd  SETTINGS.json  SLIDES_FOLDER  RESULTS_FOLDER  [--map A=B ...]
setlocal
set "BLOCK01_BATCH_CWD=%CD%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0block01.ps1" %*
exit /b %ERRORLEVEL%
