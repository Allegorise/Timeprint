@echo off
rem Exports the original intervals to the exports folder (CSV + JSON).
python "%~dp0tools.py" export
pause
