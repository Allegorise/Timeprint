@echo off
rem Starts the tracker in the background (no window). A second start does nothing - it runs only once.
start "" pythonw "%~dp0tracker.py"
