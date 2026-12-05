@echo off
rem Data quality check: overlaps, gaps, daily totals.
python "%~dp0tools.py" check
pause
