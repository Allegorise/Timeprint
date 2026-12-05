@echo off
rem Adds the tracker to Windows Startup (it then starts by itself after sign-in).
rem To remove: delete activity-tracker.bat from the folder opened by  Win+R -> shell:startup
set "TARGET=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\activity-tracker.bat"
(
  echo @echo off
  echo start "" pythonw "%~dp0tracker.py"
) > "%TARGET%"
echo Done: %TARGET%
pause
